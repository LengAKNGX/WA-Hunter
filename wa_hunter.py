#!/usr/bin/env python3
"""WA Hunter: dependency-free differential testing for integer-array programs."""

from __future__ import annotations

import argparse
import json
import os
import random
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RunResult:
    status: str
    output: str
    stderr: str
    elapsed_ms: float


@dataclass
class HuntStats:
    """Small, deterministic telemetry used to explain what a hunt actually covered."""

    cases: int = 0
    groups: int = 0
    total_elements: int = 0
    max_t: int = 0
    max_n: int = 0
    strategy_counts: dict[str, int] = field(default_factory=dict)
    solution_non_ok: int = 0
    brute_non_ok: int = 0

    def record(self, strategy: str, cases: list[list[int]], sol: RunResult, brute: RunResult) -> None:
        self.cases += 1
        self.groups += len(cases)
        self.total_elements += sum(map(len, cases))
        self.max_t = max(self.max_t, len(cases))
        self.max_n = max(self.max_n, *(map(len, cases)))
        self.strategy_counts[strategy] = self.strategy_counts.get(strategy, 0) + 1
        self.solution_non_ok += sol.status != "ok"
        self.brute_non_ok += brute.status != "ok"


def coverage_markdown(stats: HuntStats, elapsed_ms: float) -> str:
    rows = "\n".join(
        f"| {name} | {stats.strategy_counts.get(name, 0)} |"
        for name in ArrayGenerator.STRATEGIES
    )
    average_input_size = stats.total_elements / stats.cases if stats.cases else 0
    return f"""## Test coverage

- Executed generated inputs: {stats.cases}
- Test groups: {stats.groups}
- Generated elements: {stats.total_elements}
- Average elements per input: {average_input_size:.1f}
- Maximum t / group n: {stats.max_t} / {stats.max_n}
- Total hunt time: {elapsed_ms:.2f} ms
- Non-OK runs: solution {stats.solution_non_ok}, brute {stats.brute_non_ok}

| Strategy | Cases |
|---|---:|
{rows}
"""


def load_config(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        cfg = json.load(f)
    defaults = {
        "iterations": 500,
        "seed": 20261002,
        "timeout_seconds": 1.0,
        "min_n": 1,
        "max_n": 40,
        "min_value": -100,
        "max_value": 100,
        "compiler": "g++",
        "compile_flags": ["-std=c++17", "-O2", "-Wall", "-Wextra"],
        "report": "report.md",
        "counterexample": "counterexample.txt",
        "progress_interval": 25,
        "confirmation_runs": 2,
        "input_format": "single_array",
        "min_t": 1,
        "max_t": 1,
        "max_total_n": 100000,
    }
    defaults.update(cfg)
    if defaults["min_n"] < 1 or defaults["max_n"] < defaults["min_n"]:
        raise ValueError("Require 1 <= min_n <= max_n")
    if defaults["min_value"] > defaults["max_value"]:
        raise ValueError("Require min_value <= max_value")
    if defaults["progress_interval"] < 1:
        raise ValueError("Require progress_interval >= 1")
    if not 1 <= defaults["confirmation_runs"] <= 5:
        raise ValueError("Require 1 <= confirmation_runs <= 5")
    if defaults["input_format"] not in ("single_array", "multi_array"):
        raise ValueError("Require input_format to be single_array or multi_array")
    if defaults["input_format"] == "single_array":
        defaults["min_t"] = defaults["max_t"] = 1
    if defaults["min_t"] < 1 or defaults["max_t"] < defaults["min_t"]:
        raise ValueError("Require 1 <= min_t <= max_t")
    if defaults["max_t"] * defaults["max_n"] > defaults["max_total_n"]:
        raise ValueError("Require max_t * max_n <= max_total_n")
    return defaults


def compile_cpp(source: Path, output: Path, cfg: dict) -> None:
    command = [cfg["compiler"], str(source), "-o", str(output), *cfg["compile_flags"]]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"Compilation failed: {source}\n{result.stderr}")


def encode_case(values: list[int]) -> str:
    return f"{len(values)}\n{' '.join(map(str, values))}\n"


def encode_input(cases: list[list[int]], input_format: str) -> str:
    if not cases or any(not values for values in cases):
        raise ValueError("Every input must contain at least one non-empty array")
    if input_format == "single_array":
        if len(cases) != 1:
            raise ValueError("single_array input requires exactly one test case")
        return encode_case(cases[0])
    return str(len(cases)) + "\n" + "".join(encode_case(values) for values in cases)


def run_program(executable: Path, cases: list[list[int]], timeout: float,
                input_format: str = "single_array") -> RunResult:
    start = time.perf_counter()
    try:
        result = subprocess.run(
            [str(executable.resolve())], input=encode_input(cases, input_format), capture_output=True,
            text=True, timeout=timeout,
        )
        status = "ok" if result.returncode == 0 else f"runtime_error({result.returncode})"
        return RunResult(status, result.stdout.strip(), result.stderr.strip(),
                         (time.perf_counter() - start) * 1000)
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return RunResult("timeout", stdout.strip(), stderr.strip(),
                         (time.perf_counter() - start) * 1000)


def comparison_outcome(solution: RunResult, oracle: RunResult) -> str:
    """Classify evidence without treating an unhealthy oracle as a counterexample."""
    if oracle.status != "ok":
        return "oracle_failure"
    if solution.status != "ok":
        return "candidate_failure"
    if solution.output.split() != oracle.output.split():
        return "output_mismatch"
    return "same"


def differs(solution: RunResult, oracle: RunResult) -> bool:
    return comparison_outcome(solution, oracle) in ("candidate_failure", "output_mismatch")


def result_signature(solution: RunResult, oracle: RunResult) -> tuple:
    return (solution.status, tuple(solution.output.split()),
            oracle.status, tuple(oracle.output.split()))


def confirmed_difference(run_pair, attempts: int, initial=None) -> bool:
    """Require the same valid discrepancy on every confirmation run."""
    solution, oracle = initial if initial is not None else run_pair()
    if not differs(solution, oracle):
        return False
    expected = result_signature(solution, oracle)
    for _ in range(1, attempts):
        solution, oracle = run_pair()
        if not differs(solution, oracle) or result_signature(solution, oracle) != expected:
            return False
    return True


def should_log_iteration(iteration: int, failed: bool, progress_interval: int) -> bool:
    """Keep logs readable while always showing initial strategy coverage and failures."""
    return failed or iteration <= len(ArrayGenerator.STRATEGIES) or iteration % progress_interval == 0


class ArrayGenerator:
    STRATEGIES = [
        "random", "boundary", "all_equal", "increasing", "decreasing",
        "many_duplicates", "extreme_mix",
    ]

    def __init__(self, cfg: dict, rng: random.Random):
        self.cfg, self.rng = cfg, rng
        self.weights = {name: 1 for name in self.STRATEGIES}
        self.cursor = 0

    def next_case(self) -> tuple[str, list[int]]:
        # Guarantee coverage first; later select strategies using feedback-adjusted weights.
        if self.cursor < len(self.STRATEGIES):
            strategy = self.STRATEGIES[self.cursor]
            self.cursor += 1
        else:
            strategy = self.rng.choices(
                self.STRATEGIES, weights=[self.weights[x] for x in self.STRATEGIES], k=1
            )[0]
        return strategy, self._make(strategy)

    def next_batch(self) -> tuple[str, list[list[int]]]:
        strategy, first = self.next_case()
        t = self.rng.randint(self.cfg["min_t"], self.cfg["max_t"])
        cases = [first]
        while len(cases) < t:
            cases.append(self._make(strategy))
        return strategy, cases

    def feedback(self, strategy: str, interesting: bool) -> None:
        # Agent feedback: favor strategies producing a failure or unusual execution status.
        self.weights[strategy] = min(8, self.weights[strategy] + (3 if interesting else 0))

    def _n(self) -> int:
        return self.rng.randint(self.cfg["min_n"], self.cfg["max_n"])

    def _make(self, strategy: str) -> list[int]:
        lo, hi, n = self.cfg["min_value"], self.cfg["max_value"], self._n()
        if strategy == "random":
            return [self.rng.randint(lo, hi) for _ in range(n)]
        if strategy == "boundary":
            # All-negative data catches a common max-subarray initialization bug.
            negatives = [x for x in (lo, -1) if lo <= x <= hi and x < 0]
            if negatives:
                return [self.rng.choice(negatives) for _ in range(n)]
            return [lo, hi][:n] if n <= 2 else [lo] + [hi] * (n - 1)
        if strategy == "all_equal":
            return [self.rng.choice([lo, hi, 0] if lo <= 0 <= hi else [lo, hi])] * n
        if strategy == "increasing":
            return sorted(self.rng.randint(lo, hi) for _ in range(n))
        if strategy == "decreasing":
            return sorted((self.rng.randint(lo, hi) for _ in range(n)), reverse=True)
        if strategy == "many_duplicates":
            pool = [self.rng.randint(lo, hi) for _ in range(min(3, n))]
            return [self.rng.choice(pool) for _ in range(n)]
        pool = [lo, hi]
        if lo <= 0 <= hi:
            pool.append(0)
        return [pool[i % len(pool)] for i in range(n)]


def minimize(values: list[int], predicate, min_value: int | None = None,
             max_value: int | None = None) -> tuple[list[int], int]:
    current, checks = values[:], 0
    # Delta debugging by chunks: remove increasingly small portions while failure remains.
    granularity = 2
    while len(current) >= 2:
        chunk = max(1, (len(current) + granularity - 1) // granularity)
        reduced = False
        for start in range(0, len(current), chunk):
            candidate = current[:start] + current[start + chunk:]
            if not candidate:
                continue
            checks += 1
            if predicate(candidate):
                current, reduced = candidate, True
                granularity = max(2, granularity - 1)
                break
        if not reduced:
            if granularity >= len(current):
                break
            granularity = min(len(current), granularity * 2)

    # Greedily shrink each value toward simple representatives.
    for i in range(len(current)):
        original = current[i]
        candidates = [0]
        if original != 0:
            candidates += [1 if original > 0 else -1]
            x = original
            while abs(x) > 1:
                x = x // 2 if x >= 0 else -((-x) // 2)
                candidates.append(x)
        for value in dict.fromkeys(candidates):
            if min_value is not None and value < min_value:
                continue
            if max_value is not None and value > max_value:
                continue
            if value == current[i]:
                continue
            candidate = current[:]
            candidate[i] = value
            checks += 1
            if predicate(candidate):
                current = candidate
                break
    return current, checks


def minimize_batch(cases: list[list[int]], predicate, min_value: int | None = None,
                   max_value: int | None = None) -> tuple[list[list[int]], int]:
    """Minimize a multi-test input, first by test groups and then within groups."""
    current = [values[:] for values in cases]
    checks = 0
    granularity = 2
    while len(current) >= 2:
        chunk = max(1, (len(current) + granularity - 1) // granularity)
        reduced = False
        for start in range(0, len(current), chunk):
            candidate = current[:start] + current[start + chunk:]
            if not candidate:
                continue
            checks += 1
            if predicate(candidate):
                current, reduced = candidate, True
                granularity = max(2, granularity - 1)
                break
        if not reduced:
            if granularity >= len(current):
                break
            granularity = min(len(current), granularity * 2)

    for index in range(len(current)):
        def group_fails(values: list[int], index: int = index) -> bool:
            candidate = [group[:] for group in current]
            candidate[index] = values
            return predicate(candidate)

        minimized, group_checks = minimize(
            current[index], group_fails, min_value, max_value
        )
        current[index] = minimized
        checks += group_checks
    return current, checks


def fenced(text: str) -> str:
    return text if text else "(empty)"


def write_report(path: Path, original: list[list[int]], minimized: list[list[int]], strategy: str,
                 iteration: int, sol: RunResult, brute: RunResult, checks: int, cfg: dict,
                 stats: HuntStats, elapsed_ms: float) -> None:
    content = f"""# WA Hunter Report

## Result

Counterexample found on iteration **{iteration}** using strategy **{strategy}**.
The original input had {len(original)} test group(s) and {sum(map(len, original))} element(s);
minimization reduced it to {len(minimized)} group(s) and {sum(map(len, minimized))} element(s).

## Minimized counterexample

```text
{encode_input(minimized, cfg['input_format']).rstrip()}
```

## Program behavior

| Program | Status | Time | Output |
|---|---|---:|---|
| solution | {sol.status} | {sol.elapsed_ms:.2f} ms | `{fenced(sol.output)}` |
| brute | {brute.status} | {brute.elapsed_ms:.2f} ms | `{fenced(brute.output)}` |

{coverage_markdown(stats, elapsed_ms)}

## Minimization

- Deletion and value-shrinking checks: {checks}
- Random seed: {cfg['seed']}
- Run budget: {cfg['iterations']} iterations
- Output comparison ignores whitespace differences.

## Reproduce

Run the compiled programs with the contents of `{cfg['counterexample']}` as standard input.
"""
    path.write_text(content, encoding="utf-8")


def write_no_difference_report(path: Path, cfg: dict, stats: HuntStats, elapsed_ms: float) -> None:
    content = f"""# WA Hunter Report

## Result

No discrepancy was found within the configured test budget. This means only that
the candidate and oracle behaved the same on the generated cases; it is **not a
proof of correctness**.

{coverage_markdown(stats, elapsed_ms)}

## Reproduce

- Random seed: {cfg['seed']}
- Requested run budget: {cfg['iterations']} iterations
- Input format: {cfg['input_format']}
- t range: [{cfg['min_t']}, {cfg['max_t']}]
- n range: [{cfg['min_n']}, {cfg['max_n']}]
- value range: [{cfg['min_value']}, {cfg['max_value']}]

Increase the budget, adjust the legal range, or add problem-specific strategies
before drawing a stronger conclusion.
"""
    path.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Find and minimize counterexamples by differential testing.")
    parser.add_argument("--solution", default="examples/solution.cpp")
    parser.add_argument("--brute", default="examples/brute.cpp")
    parser.add_argument("--config", default="examples/config.json")
    args = parser.parse_args()

    root = Path.cwd()
    cfg = load_config(root / args.config)
    # Do not leave a counterexample from an earlier run beside a clean report.
    (root / cfg["counterexample"]).unlink(missing_ok=True)
    suffix = ".exe" if os.name == "nt" else ""
    build = root / ".wa_hunter_build"
    build.mkdir(exist_ok=True)
    solution_exe, brute_exe = build / f"solution{suffix}", build / f"brute{suffix}"
    print("[agent] compiling candidate and oracle...")
    compile_cpp(root / args.solution, solution_exe, cfg)
    compile_cpp(root / args.brute, brute_exe, cfg)

    rng, generator = random.Random(cfg["seed"]), ArrayGenerator(cfg, random.Random(cfg["seed"]))
    del rng  # generator owns the deterministic random stream
    stats, hunt_start = HuntStats(), time.perf_counter()
    for iteration in range(1, cfg["iterations"] + 1):
        strategy, cases = generator.next_batch()
        sol = run_program(solution_exe, cases, cfg["timeout_seconds"], cfg["input_format"])
        brute = run_program(brute_exe, cases, cfg["timeout_seconds"], cfg["input_format"])
        stats.record(strategy, cases, sol, brute)
        outcome = comparison_outcome(sol, brute)
        if outcome == "oracle_failure":
            raise RuntimeError(
                f"Oracle failed on iteration {iteration}: {brute.status}. "
                "Reduce the legal range or fix the oracle before judging the candidate."
            )
        run_current = lambda: (
            run_program(solution_exe, cases, cfg["timeout_seconds"], cfg["input_format"]),
            run_program(brute_exe, cases, cfg["timeout_seconds"], cfg["input_format"]),
        )
        failed = differs(sol, brute) and confirmed_difference(
            run_current, cfg["confirmation_runs"], (sol, brute)
        )
        generator.feedback(strategy, failed or sol.status != "ok" or brute.status != "ok")
        if should_log_iteration(iteration, failed, cfg["progress_interval"]):
            print(
                f"[agent] iteration={iteration} strategy={strategy} "
                f"t={len(cases)} total_n={sum(map(len, cases))} "
                f"result={'DIFF' if failed else 'same'}"
            )
        if not failed:
            continue

        def still_fails(candidate: list[list[int]]) -> bool:
            return confirmed_difference(
                lambda: (
                    run_program(solution_exe, candidate, cfg["timeout_seconds"], cfg["input_format"]),
                    run_program(brute_exe, candidate, cfg["timeout_seconds"], cfg["input_format"]),
                ),
                cfg["confirmation_runs"],
            )

        minimized, checks = minimize_batch(
            cases, still_fails, cfg["min_value"], cfg["max_value"]
        )
        final_sol = run_program(solution_exe, minimized, cfg["timeout_seconds"], cfg["input_format"])
        final_brute = run_program(brute_exe, minimized, cfg["timeout_seconds"], cfg["input_format"])
        if not confirmed_difference(
            lambda: (
                run_program(solution_exe, minimized, cfg["timeout_seconds"], cfg["input_format"]),
                run_program(brute_exe, minimized, cfg["timeout_seconds"], cfg["input_format"]),
            ),
            cfg["confirmation_runs"], (final_sol, final_brute),
        ):
            raise RuntimeError("The minimized discrepancy was not stable enough to save.")
        counterexample = root / cfg["counterexample"]
        report = root / cfg["report"]
        counterexample.write_text(encode_input(minimized, cfg["input_format"]), encoding="utf-8")
        elapsed_ms = (time.perf_counter() - hunt_start) * 1000
        write_report(
            report, cases, minimized, strategy, iteration, final_sol, final_brute,
            checks, cfg, stats, elapsed_ms,
        )
        print(
            f"[agent] minimized {len(cases)} groups/{sum(map(len, cases))} elements -> "
            f"{len(minimized)} groups/{sum(map(len, minimized))} elements ({checks} checks)"
        )
        print(f"[agent] saved {counterexample} and {report}")
        return 1

    report = root / cfg["report"]
    write_no_difference_report(
        report, cfg, stats, (time.perf_counter() - hunt_start) * 1000
    )
    print(f"[agent] no discrepancy found; saved {report}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"WA Hunter error: {exc}", file=sys.stderr)
        sys.exit(2)

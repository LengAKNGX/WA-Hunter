"""Shared deterministic search primitives for the CLI and hosted service.

This module deliberately has no web, subprocess, database, or third-party
dependencies.  Keeping generation and minimization here prevents the local CLI
and production worker from silently developing different search semantics.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any


STRATEGIES = (
    "random", "boundary", "all_equal", "increasing", "decreasing",
    "many_duplicates", "extreme_mix",
)


def _field(result: Any, name: str) -> str:
    return result[name] if isinstance(result, Mapping) else getattr(result, name)


def _status(result: Any) -> str:
    return _field(result, "status")


def comparison_outcome(solution: Any, oracle: Any) -> str:
    if _status(oracle) != "ok":
        return "oracle_failure"
    if _status(solution) != "ok":
        return "candidate_failure"
    if _field(solution, "output").split() != _field(oracle, "output").split():
        return "output_mismatch"
    return "same"


def differs(solution: Any, oracle: Any) -> bool:
    return comparison_outcome(solution, oracle) in ("candidate_failure", "output_mismatch")


def _signature(pair):
    return tuple((_status(result), _field(result, "output").split()) for result in pair)


def confirmed_difference(run_pair, attempts=2, initial=None, *, compare=differs):
    """Return whether the same valid discrepancy appeared on every attempt."""
    first = run_pair() if initial is None else initial
    if _status(first[1]) != "ok" or not compare(*first):
        return False
    expected = _signature(first)
    for _ in range(1, attempts):
        pair = run_pair()
        if _signature(pair) != expected:
            return False
    return True


class OracleFailure(RuntimeError):
    def __init__(self, iteration: int, status: str):
        self.iteration, self.status = iteration, status
        super().__init__(
            f"Oracle failed on iteration {iteration}: {status}. "
            "Reduce the legal range or fix the oracle before judging the candidate."
        )


class UnstableDifference(RuntimeError):
    pass


@dataclass
class SearchStats:
    cases: int = 0
    groups: int = 0
    max_t: int = 0
    total_elements: int = 0
    max_n: int = 0
    strategy_counts: dict[str, int] = field(default_factory=dict)
    solution_non_ok: int = 0
    brute_non_ok: int = 0
    elapsed_ms: float = 0.0

    def record(self, strategy: str, cases: list[list[int]], solution: Any, brute: Any) -> None:
        self.cases += 1
        self.groups += len(cases)
        self.max_t = max(self.max_t, len(cases))
        self.total_elements += sum(map(len, cases))
        self.max_n = max(self.max_n, max(map(len, cases)))
        self.strategy_counts[strategy] = self.strategy_counts.get(strategy, 0) + 1
        self.solution_non_ok += _status(solution) != "ok"
        self.brute_non_ok += _status(brute) != "ok"


@dataclass
class HuntOutcome:
    found: bool
    stats: SearchStats
    strategy: str = ""
    iteration: int = 0
    original: list[list[int]] = field(default_factory=list)
    minimized: list[list[int]] = field(default_factory=list)
    solution: Any = None
    brute: Any = None
    minimize_checks: int = 0


def encode_case(values: list[int]) -> str:
    return f"{len(values)}\n{' '.join(map(str, values))}\n"


def encode_input(cases: list[list[int]], input_format: str) -> str:
    if not cases or any(not values for values in cases):
        raise ValueError("Every input must contain at least one non-empty array")
    if input_format == "multi_array":
        return f"{len(cases)}\n" + "".join(encode_case(values) for values in cases)
    if input_format == "single_array" and len(cases) == 1:
        return encode_case(cases[0])
    raise ValueError("Expected one array in single_array mode or a multi_array input")


class ArrayGenerator:
    """Generate reproducible integer-array cases with feedback-adjusted weights."""

    STRATEGIES = list(STRATEGIES)
    strategies = STRATEGIES  # Backward-compatible hosted-service attribute.

    def __init__(self, config: Mapping, rng: random.Random | None = None):
        self.cfg = config
        self.lo, self.hi = config["min_value"], config["max_value"]
        self.min_n, self.max_n = config["min_n"], config["max_n"]
        self.min_t = config["min_t"] if "min_t" in config.keys() else 1
        self.max_t = config["max_t"] if "max_t" in config.keys() else 1
        self.rng = rng or random.Random(config["seed"])
        self.cursor = 0
        self.weights = {name: 1 for name in self.STRATEGIES}

    def next_case(self) -> tuple[str, list[int]]:
        # Cover every structural strategy before weighted exploration begins.
        if self.cursor < len(self.STRATEGIES):
            strategy = self.STRATEGIES[self.cursor]
            self.cursor += 1
        else:
            strategy = self.rng.choices(
                self.STRATEGIES,
                weights=[self.weights[name] for name in self.STRATEGIES],
                k=1,
            )[0]
        return strategy, self._make(strategy)

    def next_batch(self) -> tuple[str, list[list[int]]]:
        strategy, first = self.next_case()
        if self.max_t == 1:
            return strategy, [first]
        count = self.rng.randint(self.min_t, self.max_t)
        return strategy, [first] + [self._make(strategy) for _ in range(count - 1)]

    def next(self) -> tuple[str, list[int]]:
        """Hosted-service compatibility alias."""
        return self.next_case()

    def feedback(self, strategy: str, interesting: bool) -> None:
        if interesting:
            self.weights[strategy] = min(8, self.weights[strategy] + 3)

    def _make(self, strategy: str) -> list[int]:
        lo, hi = self.lo, self.hi
        n = self.rng.randint(self.min_n, self.max_n)
        if strategy == "random":
            return [self.rng.randint(lo, hi) for _ in range(n)]
        if strategy == "boundary":
            # Prefer an all-negative boundary case when legal: it exposes a
            # common max-subarray initialization bug. extreme_mix still covers hi.
            negatives = [value for value in (lo, -1) if lo <= value <= hi and value < 0]
            pool = negatives or [lo, hi]
            return [pool[index % len(pool)] for index in range(n)]
        if strategy == "all_equal":
            pool = [lo, hi] + ([0] if lo <= 0 <= hi else [])
            return [self.rng.choice(pool)] * n
        if strategy == "increasing":
            return sorted(self.rng.randint(lo, hi) for _ in range(n))
        if strategy == "decreasing":
            return sorted((self.rng.randint(lo, hi) for _ in range(n)), reverse=True)
        if strategy == "many_duplicates":
            pool = [self.rng.randint(lo, hi) for _ in range(min(3, n))]
            return [self.rng.choice(pool) for _ in range(n)]
        pool = [lo, hi] + ([0] if lo <= 0 <= hi else [])
        return [pool[index % len(pool)] for index in range(n)]


def _delete_chunks(items, predicate, min_size, max_checks):
    current, checks, granularity = items[:], 0, 2
    while len(current) > min_size and (max_checks is None or checks < max_checks):
        chunk = min(len(current) - min_size, (len(current) + granularity - 1) // granularity)
        for start in range(0, len(current), chunk):
            if max_checks is not None and checks >= max_checks:
                return current, checks
            candidate = current[:start] + current[start + chunk:]
            checks += 1
            if predicate(candidate):
                current = candidate
                granularity = max(2, granularity - 1)
                break
        else:
            if chunk == 1:
                break
            granularity = min(len(current), granularity * 2)
    return current, checks


def minimize(
    values: list[int],
    predicate: Callable[[list[int]], bool],
    min_value: int | None = None,
    max_value: int | None = None,
    *,
    max_checks: int | None = None,
    min_n: int = 1,
) -> tuple[list[int], int]:
    """Shrink a failing group by deletion and value reduction."""
    current, checks = _delete_chunks(values, predicate, min_n, max_checks)

    def budget_available() -> bool:
        return max_checks is None or checks < max_checks

    for index in range(len(current)):
        if not budget_available():
            break
        original = current[index]
        candidates = [0]
        if original != 0:
            candidates.append(1 if original > 0 else -1)
            value = original
            while abs(value) > 1:
                value = value // 2 if value >= 0 else -((-value) // 2)
                candidates.append(value)
        for value in dict.fromkeys(candidates):
            if min_value is not None and value < min_value:
                continue
            if max_value is not None and value > max_value:
                continue
            if value == current[index]:
                continue
            candidate = current[:]
            candidate[index] = value
            checks += 1
            if predicate(candidate):
                current = candidate
                break
            if not budget_available():
                break
    return current, checks


def minimize_batch(
    cases: list[list[int]],
    predicate: Callable[[list[list[int]]], bool],
    min_value: int | None = None,
    max_value: int | None = None,
    *,
    min_t: int = 1,
    min_n: int = 1,
    max_checks: int | None = None,
) -> tuple[list[list[int]], int]:
    """Shrink the whole input while preserving group order and legal sizes."""
    current, checks = _delete_chunks([group[:] for group in cases], predicate, min_t, max_checks)
    for index, group in enumerate(current):
        remaining = None if max_checks is None else max_checks - checks
        if remaining == 0:
            break

        def group_fails(values):
            candidate = current[:]
            candidate[index] = values
            return predicate(candidate)

        current[index], used = minimize(
            group, group_fails, min_value, max_value, max_checks=remaining, min_n=min_n
        )
        checks += used
    return current, checks


class HuntEngine:
    """Generate, execute, confirm and minimize complete stdin inputs."""

    def __init__(
        self,
        config: Mapping,
        runner: Callable[[list[list[int]]], tuple[Any, Any]],
        compare: Callable[[Any, Any], bool] = differs,
        *,
        max_minimize_checks: int | None = None,
        confirmation_runs: int = 2,
    ):
        self.config = config
        self.runner = runner
        self.compare = compare
        self.max_minimize_checks = max_minimize_checks
        self.confirmation_runs = confirmation_runs

    def run(
        self,
        iterations: int,
        on_case: Callable[[int, str, list[list[int]], Any, Any, bool], None] | None = None,
        *,
        stats: SearchStats | None = None,
    ) -> HuntOutcome:
        if stats is None:
            stats = SearchStats()
        started = time.perf_counter()
        try:
            return self._search(iterations, on_case, stats)
        finally:
            stats.elapsed_ms = (time.perf_counter() - started) * 1000

    def _search(self, iterations, on_case, stats):
        generator = ArrayGenerator(self.config)
        unstable = False

        def confirm(cases, initial=None):
            return confirmed_difference(
                lambda: self.runner(cases), self.confirmation_runs, initial, compare=self.compare
            )

        for iteration in range(1, iterations + 1):
            strategy, cases = generator.next_batch()
            solution, brute = self.runner(cases)
            stats.record(strategy, cases, solution, brute)
            if _status(brute) != "ok":
                raise OracleFailure(iteration, _status(brute))
            observed = self.compare(solution, brute)
            failed = observed and confirm(cases, (solution, brute))
            unstable |= observed and not failed
            generator.feedback(strategy, observed or _status(solution) != "ok")
            if on_case:
                on_case(iteration, strategy, cases, solution, brute, failed)
            if not failed:
                continue

            failure_statuses = (_status(solution), _status(brute))

            def preserves_failure(candidate, initial=None):
                return confirmed_difference(
                    lambda: self.runner(candidate), self.confirmation_runs, initial,
                    compare=lambda a, b: (
                        (_status(a), _status(b)) == failure_statuses and self.compare(a, b)
                    ),
                )

            minimized, checks = minimize_batch(
                cases,
                preserves_failure,
                self.config["min_value"],
                self.config["max_value"],
                min_t=generator.min_t,
                min_n=generator.min_n,
                max_checks=self.max_minimize_checks,
            )
            final_pair = self.runner(minimized)
            if not preserves_failure(minimized, final_pair):
                raise UnstableDifference("The minimized discrepancy was not stable enough to save.")
            return HuntOutcome(
                found=True,
                stats=stats,
                strategy=strategy,
                iteration=iteration,
                original=cases,
                minimized=minimized,
                solution=final_pair[0],
                brute=final_pair[1],
                minimize_checks=checks,
            )

        if unstable:
            raise UnstableDifference("Observed discrepancies could not be reproduced reliably.")
        return HuntOutcome(found=False, stats=stats)

# WA Hunter

> 用差分测试自动寻找并缩小 C++ 数组算法的反例。  
> Find and minimize counterexamples for C++ array algorithms with differential testing.

WA Hunter 的核心 CLI 是一个零付费 API、零 LLM 依赖的课程项目 MVP。用户提供候选
程序 `solution.cpp`、可信的小数据程序 `brute.cpp` 和配置文件，Agent 会自动编译、
生成测试、执行对拍，并在发现输出不一致后缩小反例。在线服务另提供可选的
DeepSeek 辅助模式：根据题面生成独立 Oracle，编译后必须经过管理员审核才能对拍。

WA Hunter is a dependency-free course-project MVP. Given a candidate
`solution.cpp`, a trusted `brute.cpp`, and a JSON configuration, it compiles
both programs, generates tests, compares their behavior, and minimizes the
first counterexample it finds.

**在线服务 / Live service:** [https://lenga.com.cn](https://lenga.com.cn)

准备邀请同学完整试用时，请直接转发 [WA Hunter 完整试用指南](USER_TEST_GUIDE.md)。

## 它为什么是 Agent？ / Why is it an agent?

```mermaid
flowchart LR
    A[选择测试策略] --> B[生成数组]
    B --> C[运行 solution 与 brute]
    C --> D{输出一致?}
    D -- 是 --> E[更新策略权重]
    E --> A
    D -- 否 --> F[删除元素]
    F --> G[收缩数值]
    G --> H[输出反例与报告]
```

它执行完整的 **选择动作 → 使用工具 → 观察反馈 → 更新策略** 循环。

## 快速开始 / Quick start

需要 Python 3.9+ 和可通过 `g++` 调用的 C++17 编译器。

```powershell
python wa_hunter.py
```

默认示例是 Codeforces **Harder Horizons**：

- `examples/solution.cpp`：`O(n)` 贪心候选程序；
- `examples/brute.cpp`：独立的 `O(n^3)` 小数据动态规划 Oracle；
- `examples/config.json`：确定性测试配置。

默认示例使用多测试组格式：第一行是 `t`，随后每组包含一行 `n` 和一行
`n` 个整数。配置中的 `input_format` 也可以设为 `single_array`，兼容原来的
单组 `n + 数组` 格式。

使用自己的程序：

```powershell
python wa_hunter.py --solution path/to/solution.cpp --brute path/to/brute.cpp --config path/to/config.json
```

发现差异时程序返回退出码 `1`，并生成：

- `counterexample.txt`：仍能触发差异的最小化输入；
- `report.md`：执行状态、输出、耗时、策略覆盖、测试规模统计和复现说明。

无论是否找到反例，报告都会列出实际执行输入数、测试组数、生成元素总数、最大
`t`/`n`、各策略命中次数和异常运行计数。“未找到”只表示在这些已记录的测试范围
内没有观察到差异，不代表候选程序已被证明正确。

长任务默认只输出最初七种策略、每 25 轮检查点和实际差异，避免终端被重复的
`same` 日志淹没；可通过 `progress_interval` 调整检查点间隔。

退出码 `0` 表示测试预算内未发现差异，**不等于证明程序正确**；退出码 `2`
表示配置、编译或环境错误。

为避免把 Oracle 超时误判成候选程序错误，只有 Oracle 正常结束时，候选程序异常或
输出不同才构成有效反例。差异和最小化结果默认都会重复执行两次并要求状态、输出
一致；可用 `confirmation_runs` 在 1–5 次之间调整复验次数。

## 一键看错误示范 / Reproducible demo

`demo/buggy_solution.cpp` 故意使用了错误的“统计相邻上升”思路。运行：

```powershell
python wa_hunter.py --solution demo/buggy_solution.cpp --brute examples/brute.cpp --config demo/config.json
```

你将得到类似 [demo/report.md](demo/report.md) 的最小反例报告。

## 测试策略 / Test strategies

每次运行首先保证覆盖七类数据，之后依据反馈进行加权选择：随机、边界、全部相等、
单调递增、单调递减、大量重复，以及最小值/最大值/零混合（范围允许零时）。发生
异常状态或输出差异的策略会获得更高的后续选择权重。固定 `seed` 可复现生成序列。
在线手动模式支持 `t ≤ 100`、`n ≤ 100000`，且 `max_t × max_n ≤ 100000`；
元素值覆盖完整的有符号 64 位整数范围。服务以
`iterations × max_t × max_n ≤ 1000000` 自动控制
生成工作量，并限制单个输入为 8 MiB；大规模输入仍可能使暴力 Oracle 超时。
Web 创建页会根据 `t × n` 自动降低实际轮数并展示 Oracle 超时风险，轮数和随机种子
收纳在“高级设置”中，通常无需手动调整。

## 反例最小化 / Counterexample minimization

发现差异后，WA Hunter 会：

1. 多测试组模式先使用分块 Delta Debugging 删除整组测试；
2. 再删除各组中的元素；
3. 尝试把每个值替换为 `0`、`1`/`-1`，并逐步向零折半；
4. 每次修改都重新运行两份程序，保证保存的输入仍是真实反例。

这是启发式最小化，不保证得到数学意义上的全局最小反例。

## ¥1 反例服务 / ¥1 Counterexample Service

不会配置环境，或者希望有人协助分析结果？可以点击仓库的 **Issues → Request a
counterexample** 提交公开请求。当前内测规则：

- 接受单组数组，或第一行 `t`、随后每组为 `n` 和 `n` 个整数的数组题；
- 找到并人工确认有效反例后收费 **¥1 CNY**；
- 找不到不收费；
- 完整规则见 [SERVICE.md](SERVICE.md)。

Issue、附件和评论默认公开。不要上传私有作业、比赛中仍保密的题目、密钥、个人
信息或无权分享的代码。

## 安全 / Security

这个 MVP 会执行本地原生程序。只应在自己的计算机上运行可信代码。接受陌生人代码
前必须加入操作系统级隔离、资源限制和任务队列。详情见 [SECURITY.md](SECURITY.md)。

## 在线服务 / Hosted service

核心搜索算法位于 `server/core.py`，由本地 CLI 和线上 Worker 共同调用。该模块不
依赖数据库、Web、子进程或第三方库，只负责确定性的数组生成、输入编码、共享
`HuntEngine` 编排和反例最小化。
执行环境分别由 CLI 本地适配器和服务端 Firejail 适配器负责，避免安全代码与搜索
算法互相耦合。详细分层见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

`lenga.com.cn` 已部署受控版本：注册用户既可以提交两份 C++17 源码，也可以提交
题面与候选解，由 DeepSeek Flash 生成待审核 Oracle。任务通过单并发后台队列进入
Firejail，在私有结果页查看反例和报告。候选解不会发送给模型。生产迁移、安全边界
与回滚方案见 [docs/SERVER_DEPLOYMENT.md](docs/SERVER_DEPLOYMENT.md)，服务端源码见
[server/](server/)。找到的反例先由管理员确认，再通过人工核对的 ¥1 付款流程解锁；
收款码和付款凭据不进入公开仓库。

AI Hunt 要求用户结构化填写题目合法范围。该范围作为后端权威约束，模型提出的测试
范围必须是其子集；任何扩大或偏离都会被确定性拒绝，不能进入对拍。

## 开发与许可 / Development and license

```powershell
python -m unittest discover -s tests -v
python -m py_compile wa_hunter.py
python -m py_compile server/app.py server/core.py
```

项目采用 [MIT License](LICENSE)。欢迎提交 Bug、测试策略和新的输入模型。

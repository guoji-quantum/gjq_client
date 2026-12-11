# Changelog

## 编写规范 Convention

本变更日志格式基于 [Keep a Changelog](https://keepachangelog.zh-CN/1.1.0/)，本项目遵循[语义化版本](https://semver.org/lang/zh-CN/spec/v2.0.0.html)。

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## 目录 Content

- 0.2.4 - [中文](#024-中文) | [English](#024-english)

- 0.2.3 （已废弃）- [中文](#023-中文) | [English](#023-english)

- [Previous releases: 0.2.2](Changelog%20v0.2.2.md)

<a id="024-中文"></a>

## \[0.2.4] - 2026-12-11

#### 🚀 版本更新

本版本是 `0.2.3` 发布后的紧急缺陷修复版本，重点修复在未安装 `qiskit-ibm-runtime` 的纯净基础环境中的转译插件崩溃问题，`0.2.3` 的全部新增特性与优化均包含在本版本中。

`0.2.3`版本为本地模拟器 `FAS-LOCAL` 增加可选的 `qiskit-aer` 加速引擎，移除不再使用的 `qiskit-ibm-runtime` 核心依赖，并完善 Guoji04/Guoji08 浮点概率结果兼容、作业轮询退避、本地执行链路与 MPS 高纠缠负载预警。本版本不包含破坏性接口变更，默认安装保持轻量（仅 `pip install "gjq-client[aer]"` 会安装 Aer）。

#### ✨ 新增特性

- **FAS-LOCAL 可选 Aer 加速**:

  - 新增可选依赖 extra `aer`（`qiskit-aer>=0.17.0,<0.18`）。已安装基础包的环境可直接补装，无需卸载 `gjq-client`。

  - `LocalSimulator(engine=...)` 支持 `"auto"`（默认）、`"aer"`、`"statevector"`。`"auto"` 在检测到 `qiskit-aer` 时使用 Aer，否则回退 `StatevectorSampler`（重线路发出一次性性能提示）；`engine="aer"` 在未安装加速包时于构造阶段立即报错并提示安装命令；`engine="statevector"` 强制使用原参考实现。`service.backend("FAS-LOCAL")` 仍返回默认 `LocalSimulator()`。

  - 任务日志记录实际使用的引擎名称（`qiskit-aer` 或 `StatevectorSampler`）。同一引擎内相同 `seed` 仍可复现；Aer 与 `StatevectorSampler` 的伪随机数发生器不同，跨引擎不保证逐 shot 计数一致。

  - 接入 Aer 时保持现有本地语义：量子位序 counts、测量一一对应校验、拒绝 reset 与测量后操作，并兼容多经典寄存器、64 位 seed 及非原生门（如 `iswap`）。

#### 🛠 改进优化

- **核心依赖精简与发布保护收窄**:

  - 移除不再使用的 `qiskit-ibm-runtime` 核心依赖及残留的 `IBMRetiredBackend` 与未使用辅助代码；基础安装现仅依赖 `requests`、`qiskit==2.3.0`、`python-dateutil` 与 `cryptography`。

  - Cython 二进制保护编译范围收窄为 `backend_url_config`，其余客户端模块保留为纯 Python 源码。

- **作业轮询与账户/后端查询优化**:

  - `RuntimeJob.wait_for_final_state()` 改用 `time.monotonic()` 单调时钟与指数退避轮询（0.2s 起步、2× 退避、上限 2.0s），降低轮询开销并避免系统校时引起超时漂移。

  - `GJQRuntimeService` 从本地账号缓存恢复配置时，支持使用显式传入的 `channel`、`base_url`、`backend_url`、`pqc` 与 `pq_server_fingerprint` 覆盖缓存项。

  - `service.backend()` 与 `service.least_busy()` 复用内部后端查询，不再触发命令行表格打印或冗余列表请求；后端加载提示改由 `logger.info` 输出。

- **MPS 高纠缠负载预警与测试分层**:

  - MPS 提交前负载检查补充三比特及以上门、长程非局域多比特门及深层纠缠层数的启发式 `UserWarning` 提醒；当比特数 ≤ 32 时提示优先考虑全振幅模拟器（`FAS-GPU` / `FAS-CPU` / `FAS-LOCAL`）。

  - 仓库测试按 `tests/local/`（离线）与 `tests/cloud/`（`smoke` / `release` / `extended`）分层，支持按后端车道并行与离线预检/熔断保护。

#### 🐛 问题修复

- **Guoji04 / Guoji08 浮点概率结果兼容**:

  - `RuntimeJob` 与 PennyLane 设备（`GJQDevice`）将归一化浮点概率还原逻辑扩展至 `Guoji04` 和 `Guoji08`：当服务端 `counts` 返回浮点概率时保留 `probabilities` 并按 `shots` 还原整数频次，按测量经典比特串宽度校验，同时保留历史整数频次（含丢 shot）兼容。

- **FAS-LOCAL 跳过无效序列化并拦截动态控制流**:

  - 本地 `Sampler` 与 `Estimator` 直接将 `QuantumCircuit` 传入 `LocalRuntimeClient`，跳过多余的 JSON 分层与 QASM2 往返序列化。

  - 显式拒绝包含 `ControlFlowOp` 动态控制流的本地线路。


使用示例见 [README](../README.md)。

---

<a id="024-english"></a>

## \[0.2.4] - 2026-12-11

#### 🚀 Release Update

This release is an urgent bug-fix update following `0.2.3`. All features introduced in `0.2.3` are included (see the `0.2.3` section below).

`0.2.3`  adds an optional `qiskit-aer` acceleration engine for the local simulator `FAS-LOCAL`, removes the unused `qiskit-ibm-runtime` core dependency, and improves Guoji04/Guoji08 float-probability handling, job-status polling, local execution, and MPS workload warnings. There are no breaking API changes; the default install stays lightweight and only `pip install "gjq-client[aer]"` installs Aer.

#### ✨ Features

- **Optional Aer acceleration for FAS-LOCAL**:

  - Added the optional extra `aer` (`qiskit-aer>=0.17.0,<0.18`). Environments that already have the basic package can add the extra in place without uninstalling `gjq-client`.

  - `LocalSimulator(engine=...)` accepts `"auto"` (default), `"aer"`, and `"statevector"`. `"auto"` uses Aer when `qiskit-aer` is importable and otherwise falls back to `StatevectorSampler` (warning once on heavy circuits). `"aer"` fails immediately on construction with an install hint if the extra is missing. `"statevector"` forces the original reference implementation. `service.backend("FAS-LOCAL")` still returns the default `LocalSimulator()`.

  - Task logs record the engine that actually ran (`qiskit-aer` or `StatevectorSampler`). The same `seed` remains reproducible within one engine. Aer and `StatevectorSampler` use different PRNGs, so shot-by-shot counts need not match across engines.

  - Aer integration keeps existing local semantics: qubit-order counts, one-to-one measurement checks, and rejection of reset and post-measurement ops, with compatibility for multi-register measurements, 64-bit seeds, and non-native gates such as `iswap`.

#### 🛠 Improvements

- **Lighter core dependencies and narrower binary packaging**:

  - Removed the unused `qiskit-ibm-runtime` core dependency along with unused legacy helpers such as `IBMRetiredBackend`. Base installation now depends only on `requests`, `qiskit==2.3.0`, `python-dateutil`, and `cryptography`.

  - Narrowed Cython compilation to `backend_url_config`, keeping the remaining client modules as plain Python source.

- **Job polling, cached-account overrides, and quieter backend lookup**:

  - Updated `RuntimeJob.wait_for_final_state()` to use `time.monotonic()` deadlines and exponential backoff polling (0.2s initial interval, 2× factor, 2.0s cap), reducing redundant polling traffic and avoiding wall-clock timeout drift.

  - Allowed explicit `channel`, `base_url`, `backend_url`, `pqc`, and `pq_server_fingerprint` arguments to override values loaded from the local account cache in `GJQRuntimeService`.

  - Updated `service.backend()` and `service.least_busy()` to query backends internally without printing CLI tables or making redundant list calls, and switched backend-load messages to `logger.info`.

- **MPS entanglement warnings and tiered test suite**:

  - Added heuristic `UserWarning` checks before MPS submission for circuits with heavy 3+-qubit gate counts, non-local multi-qubit gates, or deep entangling layers, suggesting full-amplitude simulators (`FAS-GPU` / `FAS-CPU` / `FAS-LOCAL`) when `num_qubits <= 32`.

  - Reorganized tests into `tests/local/` (offline) and `tests/cloud/` (`smoke` / `release` / `extended`) with per-backend parallel lanes, preflight checks, and circuit breakers.

#### 🐛 Fixes

- **Guoji04 / Guoji08 float-probability result compatibility**:

  - Extended normalized float-probability count recovery in `RuntimeJob` and `GJQDevice` to `Guoji04` and `Guoji08`, exposing `probabilities` and reconstructing integer `counts` from `shots` while preserving backward compatibility with integer counts (including dropped shots).

- **Local execution serialization and control-flow validation**:

  - Passed `QuantumCircuit` directly to `LocalRuntimeClient` in local `Sampler` and `Estimator` runs, skipping unnecessary JSON layer encoding and QASM2 round-trips.

  - Explicitly rejected `ControlFlowOp` dynamic control flow on `FAS-LOCAL`.

#### 📚 Documentation

- Updated the README, Chinese and English v0.2 user guides, PyPI release guide, release testing guide, and PennyLane examples for 0.2.3, covering the `[aer]` extra, `LocalSimulator(engine=...)`, removal of `qiskit-ibm-runtime`, and the narrowed Cython protection scope.

See the [README](../README.md) for examples.

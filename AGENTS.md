# 基于 LLM 的 Solidity 反编译方案

## 一、目标与定位

面向未开源合约字节码，构建一套「静态分析 → LLM 反编译 → 编译修复 → 聚合输出 → 语义验证」的流水线，产出**可读、可编译的 Solidity 草稿**。

定位：**LLM 负责「翻译」，静态分析与编译器负责「约束与校验」。**

设计取舍（相对原始设想）：
- **不做 trace 循环压缩。** 循环压缩（把重复 SLOAD/SSTORE 归纳为参数化模板）本质是循环不变量/程序综合，研究成本高、通用性差。改为直接把 TAC 与 trace 关键具体值交给 LLM，由其结合上下文自行还原循环语义。
- 静态分析层只负责「骨架 + 素材 + 消歧」：签名、函数边界、TAC、调用边、关键具体值；不做高层语义抽象。
- **LLM 统一走外部 LLM API gateway**，不自建网关、不本地部署模型、不采购 GPU。
- **语义验证走外部付费 archive RPC**（历史区块状态 + `debug_traceCall` 模拟），不自建归档节点；不做本地 fork。

## 二、整体架构

```
未开源合约字节码
        │
        ├─ Heimdall-rs ──→ 函数选择器 + 参数类型原型 → 函数签名骨架
        ├─ Gigahorse ────→ 按函数切分的 TAC → 函数体素材 + 调用边
        └─ Tenderly trace → 关键具体值（存储槽 / 读写值 / 地址 / 选择器）→ 注入 TAC
                │
                ▼
        按函数组装 prompt（签名 + 增强 TAC + 调用关系 + 约束）
                │
                ▼
        Codex harness 驱动 agent loop
                │
        ┌───────┴───────┐
        │  solc 编译     │←── 失败则错误回传，局部修复
        └───────┬───────┘
                │ 通过
                ▼
        聚合为完整 Solidity 文件
        （状态变量全局统一 + 函数体片段拼接）
                │
                ▼
        语义验证（历史交易差分回放 · 外部付费 archive RPC）
                │
                ▼
        可编译 Solidity 输出
```

## 三、各层设计要点

### 1. 静态分析层

**Heimdall-rs**
- 提取函数选择器与参数类型原型（prototype micro F1 ≈ 0.777），作为函数签名骨架。
- 输出视为「初稿」，允许缺参/误判，最终以编译与回放结果为准。

**Gigahorse**
- 产出按函数组织的三地址码（TAC），提取函数边界与内部调用边。
- private 函数识别召回率约 65%，调用图不完整处用 trace 补齐。

**Tenderly trace 处理**
- 按 CALL 节点切分调用上下文。
- 提取关键具体值：存储槽数值、读写数据值、调用者/被调用者地址、calldata 选择器。
- 将具体值注入 Gigahorse TAC，消解符号内存歧义。
- **不生成循环模板。** 循环语义由 LLM 结合 TAC 与 trace 具体值自行还原。

### 2. Prompt 组装层

按函数粒度组装，每个函数 prompt 包含：

- 函数签名（来自 Heimdall）；
- 该函数的 TAC 片段（来自 Gigahorse，已注入关键具体值）；
- 显式声明的内部调用关系（「本函数调用了函数 B，签名为 X」）；
- trace 关键具体值摘要（存储槽、读写值、地址、选择器）。

约束：
- 只输出函数签名与函数体，**不含** pragma / contract / 状态变量声明；
- 不使用 import，依赖内联最小定义；
- 状态变量清单由全局 SLOAD/SSTORE 分析统一推断，**不在单函数 prompt 中声明**。

### 3. Agent Loop 层

用 Codex harness，不自建 LLM 网关。harness 提供对话状态管理、工具调用解析、沙箱边界、上下文压缩。**LLM 调用统一经外部 LLM API gateway**（模型选型、配额、计费均在 gateway 侧统一管理，harness 只持有 gateway 凭证）。将以下能力封装为工具挂入：

- solc 编译（返回结构化错误）；
- Tenderly trace 回放；
- 差分测试执行（外部付费 archive RPC 的 `debug_traceCall` + `stateOverride`）。

编译失败时，错误信息回传 LLM 做**局部修复**（只改出错函数或声明行），不重新生成整个合约。SCDBench 显示大部分执行问题可通过一次同模型修复调用解决。

### 4. 聚合层

- 状态变量声明从全局分析统一生成，插入合约顶部；
- LLM 输出的函数体片段按调用图拓扑序拼接进同一个 contract 块；
- 拼接后用 solc 做全局编译校验，失败则局部修复。

常见聚合失败：签名不一致、状态变量重复声明、可见性缺失——均由编译器反馈定位。

### 5. 语义验证层

用历史交易回放验证反编译结果：将反编译得到的代码（或中间表示）在相同交易序列上执行，与原始字节码逐项比对副作用（账户状态、存储键值、事件日志、返回值）。验证率低的函数优先送入修复循环。Gigahorse TAC 的历史交易验证率约 66.79%。

实现约束：
- **历史区块状态通过外部付费 archive RPC 获取**，不自建归档节点；回放用 `debug_traceCall` + `stateOverride`（单笔历史交易：把反编译合约的 runtime 覆盖到原地址 code，模拟执行后对比 storage / logs / 返回值 / revert）；
- **只做单笔交易对比**，不做多笔序列回放、不做本地 fork（依赖 provider 支持 `debug_traceCall` 的 `stateOverrides`）；
- 需按调用次数与并发数核算 archive RPC 的配额与成本（重放是主要外部开销之一）。

## 四、外部依赖与边界

| 类别 | 来源 | 说明 |
|---|---|---|
| 模型推理 | 外部 LLM API gateway | 统一入口、配额/计费/选型；不本地部署、不用 GPU |
| 历史状态 / trace | 外部付费 archive RPC + Tenderly | 历史区块状态、trace、`debug_traceCall` 回放；不自建归档节点 |
| 编译 | 本地 solc 多版本 | 轻量、可容器化、无状态 |
| 静态分析 | 本地 Heimdall-rs / Gigahorse | CPU/内存型，可并行 worker |
| 存储 | 自建对象存储 + 元数据库 + 队列 | 仅存 bytecode / TAC / trace 摘要 / 产物 / 任务状态 |

## 五、部署与性能目标（MVP）

**目标 SLA：单合约端到端 ≤ 30 分钟。** 离线批处理模式，非交互式；用队列 + worker + 重试组织，允许单个合约跑满时间预算。

**宿主机基线：Debian 13 (trixie) amd64**（glibc 2.41，可直接运行 Heimdall 预编译二进制；初始化脚本 `scripts/bootstrap-debian13.sh`，过程记录见 `docs/environment-setup.md`）。

**硬件基线：2C4G 单 worker 可行。** 时间预算放宽后，慢不是瓶颈、**内存才是硬约束**：
- 单 worker 一次只跑 1 个合约（Gigahorse 单并发）；
- 直接使用 Gigahorse 官方预构建镜像 `ghcr.io/nevillegrech/gigahorse-toolchain:latest`（amd64/arm64 均有 install 脚本），无需本地构建；批处理场景直接 `docker run`（去掉 wrapper 的 `-it`）；
- 限制 Soufflé 并发（1–2）、JVM 堆 ~1.5 GB，其余留给 Soufflé；
- 配 4–8 GB swap（30 分钟预算内慢速 swap 可接受），容器 cgroup 设内存上限防止失控；
- 超过阈值（如字节码 > 15–20 KB）或 OOM 的合约标记为 large：MVP 阶段降级到 Heimdall-only 骨架，或路由到 8C16G 兜底机。

**单合约时间预算（参考）**

| 阶段 | 预算 |
|---|---|
| Tenderly trace 拉取 + 关键值提取 | 1–2 min |
| Gigahorse（单并发，轻量阶段） | 5–15 min |
| Heimdall | < 15 s |
| 按函数 prompt + LLM + 编译修复（多轮） | 5–15 min（函数级可并发调 gateway） |
| 聚合 + solc 全局编译 | < 1 min |
| 差分回放（archive RPC） | 1–5 min |
| 合计 | ≤ 30 min（含重试余量） |

**吞吐与扩展**
- 单 worker 按 30 min/合约 → 约 48 合约/天（按成功率与重试折算后更低）；
- 需要 1000 合约/天 → 约 20–30 个 2C4G worker，**横向扩展而非升级单机**；
- 函数级 LLM 调用是 I/O 型，可在合约内并发（如 4–8 并发）压缩 LLM 时间；Gigahorse 保持单并发；
- 所有外部调用（LLM gateway / archive RPC）需设独立超时、重试与限流，避免单合约耗尽 30 分钟预算。

## 六、简化后的已知限制

- **循环还原质量依赖 LLM。** 去掉 trace 循环压缩后，复杂循环（嵌套/跨函数/依赖 storage 的循环）可能还原不准，需靠编译与回放反馈兜底。
- **差分回放存在存储布局映射问题。** 反编译合约的存储布局通常与原始字节码不一致，回放比对前需先做槽位映射/对齐，否则会大量误报失败。
- **同地址换代码回放**依赖外部 archive RPC 的 `debug_traceCall` + `stateOverride` 能力。
- **外部成本会随规模线性放大。** LLM API gateway 的 token 与 archive RPC 的调用量是最主要的变动成本，需按合约/函数做计量与限额。
- **质量天花板：** 论文数字本身表明约 1/3 合约/函数难以可靠处理，验收应定在「可编译草稿 + 部分语义正确」。

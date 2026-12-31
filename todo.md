# llm-decompile Review TODO（质量优先）

> 目标：提高反编译代码的**语义正确性、可编译率、完整性和可读性**。
>
> 说明：本项目不是商业产品，不建设 confidence / 置信度 / 商业指标体系。验证只作为发现语义差异并驱动自动修复的反馈工具。
>
> 路径基于当前 main 分支（`cf3cf64`）。

## P0：直接决定反编译质量的核心问题

- [ ] **锁定函数签名和 selector 契约，保证真实调用能进入正确函数**
  - [ ] 合并 Heimdall + Gigahorse + trace 的签名候选，而不是只用 Gigahorse 名称
  - [ ] 解析并保留 ABI 的 `outputs`、`stateMutability`
  - [ ] 为每个 public selector 生成固定的函数签名/入口，LLM 只负责函数体
  - [ ] 内部函数签名先统一生成并锁定，避免各函数独立猜签名
  - [ ] 对未知名称、未知参数类型的 selector 使用显式 dispatcher，避免 Solidity 名字猜错后真实交易无法命中
  - [ ] 用 solc `evm.methodIdentifiers` 校验生成代码的 selector 集合
  - 位置：`apps/worker/stages/heimdall.py:47-51`、`apps/worker/stages/aggregate.py`、`packages/core/db.py:312-316`、`packages/core/parsers/heimdall.py:23-31`、`packages/core/solc.py:17-19`、`packages/core/prompts.py:61-112`

- [ ] **把 trace 摘要改成能还原语义的有序事件流**
  - [ ] 保留进入合约时的 `msg.sender`、`msg.value`、calldata 原始值
  - [ ] 保留返回值和 revert data
  - [ ] 保留 SLOAD/SSTORE/CALL 的实际发生顺序，不无条件去重
  - [ ] 保留循环中的重复事件、调用 gas、调用深度和调用路径
  - [ ] 明确展示每条外部调用与目标合约的关系
  - [ ] 将关键具体值关联到对应 TAC 语句，而不是只在 prompt 末尾给出孤立摘要
  - 位置：`packages/core/tenderly.py:52-93`、`packages/core/prompts.py:34-58`

- [ ] **建立 EVM 语义约束库，减少 Solidity 高层语义偏差**
  - [ ] HEADER 增加统一 helper：`_sload/_sstore`、`_revert`、`_log0.._log4`、`_mapSlot`、`_arraySlot`、`_shortStringLoad`、`_shortStringStore`、`_call/_staticcall/_delegatecall`
  - [ ] 明确 Solidity 0.8 checked arithmetic 与 EVM 2^256 wrapping 的差异，默认 `unchecked` 或显式 helper
  - [ ] 不再用注释替代事件，至少保留 raw log helper
  - [ ] 明确 mapping、动态数组、packed storage、短/长字符串编码规则
  - [ ] 区分 CALL / STATICCALL / DELEGATECALL / CALLCODE 的调用上下文
  - [ ] 避免 `require(..., "")` 等额外 revert data 改变原始 revert 语义
  - 位置：`apps/worker/stages/aggregate.py:19-30`、`packages/core/prompts.py:6-17`

- [ ] **函数级编译和修复前置，避免单函数错误拖垮整个合约**
  - [ ] 先在固定签名和最小 harness 中逐个编译函数
  - [ ] 语法、类型、内部调用签名问题在单函数阶段修复
  - [ ] 修复时锁定函数签名，只允许 LLM 修改函数体
  - [ ] 修复优先做最小 diff，不要求整函数重写
  - [ ] 聚合阶段只处理跨函数重复声明、可见性、继承和全局布局问题
  - [ ] 记录每次修复前后的具体编译错误，避免无效循环
  - 位置：`apps/worker/stages/aggregate.py:105-149`

- [ ] **用验证结果驱动质量修复，而不是只做通过/失败判定**
  - [ ] 在同一个 block-1 状态下直接比较「原始字节码 vs 候选字节码」
  - [ ] 不再将 `control != actual` 简单当作跳过理由，至少保留为诊断信息
  - [ ] 将 logs、外部 call tree、外部账户 storage/余额/nonce 变化纳入 diff 和修复输入
  - [ ] 比较完整 return/revert data，而不只是 error 文本
  - [ ] 增加失败交易和负向输入样本，覆盖 revert、授权失败、错误 selector、边界输入
  - [ ] 修复时把具体差异（哪个 slot、哪个返回值、哪条 log、哪个 call）定位到对应函数
  - [ ] 同一 selector 至少保留不同状态/不同输入方向的样本，避免只修单笔特例
  - 位置：`apps/worker/stages/validate.py:193-330`、`packages/core/replay.py:82-125`

- [ ] **增加完整性门控，防止“缺函数也算完成”**
  - [ ] 所有识别出的 public selector 必须有对应实现，否则继续修复或明确失败
  - [ ] LLM 失败或输出为空时不能静默跳过该函数
  - [ ] `compiled=false` 不能作为成功产物继续进入后续成功状态
  - [ ] 无 trace、无法验证时保留未经验证状态，但不能伪装成语义已完成
  - 位置：`apps/worker/main.py:93-97`、`apps/worker/stages/llm.py:47-50`、`apps/worker/stages/aggregate.py:53-71`

- [ ] **正确处理代理合约**
  - [ ] 检测 EIP-1967 implementation slot
  - [ ] 检测 EIP-1167 minimal proxy
  - [ ] 写入 `bytecodes.is_proxy`、`bytecodes.impl_address`
  - [ ] 反编译实现合约，而不是只反编译 proxy stub
  - [ ] 验证时在正确地址/上下文下模拟 delegatecall 语义
  - 位置：`apps/worker/stages/fetch_bytecode.py:23-31`

## P1：进一步提升反编译语义质量

- [ ] **让 LLM 输入包含更完整的函数/合约上下文**
  - [ ] 在 prompt 中给出函数输入输出类型、mutability、是否 payable
  - [ ] 给出被调用内部函数的签名和参数顺序，而不是只给名字
  - [ ] 给出同一条交易中进入/离开目标合约的上下文
  - [ ] 给出已知事件 topic、mapping slot 结构和候选状态变量类型
  - [ ] 控制 prompt 长度时优先保留语义关键事实，不要只截取前 N 条

- [ ] **增强循环、分支和存储模式还原**
  - [ ] 根据 trace 中的重复 slot 读写识别循环结构
  - [ ] 使用调用次数和 concrete value 约束数组长度、循环边界和累计器
  - [ ] 区分单次读写、循环读写和条件分支
  - [ ] 对 mapping/动态数组 key 组合做明确的 slot 推理
  - [ ] 把循环和分支的结构化为 TAC blocks/edges，而不是完全依赖 LLM 猜测

- [ ] **全局状态变量分析和可读性 lowering**
  - [ ] 区分 canonical executable IR 和 readability lowering
  - [ ] 从全局 SLOAD/SSTORE 推断固定 slot、mapping、动态数组、packed field、字符串和事件主题
  - [ ] 验证通过后再生成状态变量声明和可读访问代码，避免提前改变 storage layout
  - [ ] 按调用图拓扑序组织函数，消除重复声明和重复 helper
  - [ ] 对短字符串、事件、ERC20/ERC721 常见模式做确定性 lowering
  - 位置：`apps/worker/stages/aggregate.py:53-72`

- [ ] **改进自动修复闭环**
  - [ ] 只在失败函数及其真实调用链附近做局部修复
  - [ ] 一次修复只处理一个根因，避免同时改多个函数导致回归
  - [ ] 禁止修复时悄悄改变已经锁定的 selector、参数类型和返回值类型
  - [ ] 引入“修改前后验证差异”对比，回滚没有改善的修改
  - [ ] 识别反复失败的函数，切换策略而不是重复同样 prompt
  - [ ] 把编译错误和回放 diff 的函数定位精确到行/函数

- [ ] **增加与真实合约差异相关的样本**
  - [ ] 失败交易/revert 交易
  - [ ] 非授权调用和边界数值
  - [ ] fallback / receive / 未知 selector
  - [ ] 多 selector 嵌套调用和代理 delegatecall
  - [ ] 循环、动态数组、字符串、事件、packed storage
  - [ ] 每个样本保留输入 calldata、原始返回值、logs、storage diff 和调用树

- [ ] **建立质量回归集（不做 confidence 打分）**
  - [ ] WETH9：标准 ERC20 + payable fallback
  - [ ] EIP-1967 proxy + implementation
  - [ ] 含复杂循环、动态数组、字符串、事件、access control 的合约
  - [ ] 多 selector、未知 selector、fallback 合约
  - [ ] 编译失败或 LLM 输出不完整的负例
  - [ ] 保存 `git_commit`、`prompt_version`、`model`、`solc_version`、`code_hash`
  - [ ] 只比较“哪些函数/行为仍然不一致”，不维护商业 confidence 指标

## P2：提升流水线稳定性与可运行率（服务于质量产出）

- [ ] **给阶段增加 checkpoint 和合理重试**
  - [ ] 暂时性错误（RPC 429、网络超时、LLM 5xx）按请求重试
  - [ ] 确定性的编译错/LLM 格式错不整任务重跑
  - [ ] 已完成的 Gigahorse/TAC/函数结果不因后续失败而重新生成
  - [ ] 区分 `compile_failed`、`partial`、`unverified` 等真实状态
  - 位置：`apps/worker/main.py:102-108`、`packages/core/db.py:189-200`

- [ ] **优化 LLM 调用和全局时间预算**
  - [ ] 使用共享 `httpx.Client`
  - [ ] 合约内函数级 LLM 4-8 并发，Gigahorse 保持单并发
  - [ ] 整个 task 设置 deadline，避免单函数超时耗尽 30 分钟预算
  - [ ] 检查 `finish_reason == "length"`，拒绝截断输出
  - [ ] 记录 token、重试次数、耗时，优先优化耗时和质量最差的函数
  - 位置：`apps/worker/stages/llm.py:26-51`、`packages/core/llm.py:23-49`

- [ ] **改正任务与缓存版本**
  - [ ] 任务结果键增加 `code_hash` 和 `pipeline_version`
  - [ ] 合约升级后不复用旧结果
  - [ ] 按 `(code_hash, pipeline_version)` 缓存反编译结果，避免重复 LLM 成本
  - [ ] prompt/model/solc 改变时可以产生新版本结果
  - 位置：`packages/core/db.py:100-116`、`apps/worker/stages/fetch_bytecode.py:23-31`

- [ ] **固定 Gigahorse 运行环境**
  - [ ] `gigahorse-run` wrapper 纳入仓库
  - [ ] 固定容器内存上限、JVM heap、Soufflé 并发
  - [ ] 预热并缓存 `/root/.gigahorse/cache`，避免新 worker 首次运行 15-20 分钟
  - [ ] 提前识别大 bytecode/OOM 合约并降级到 Heimdall-only 骨架
  - 位置：`apps/worker/stages/gigahorse.py:30-40`、`scripts/bootstrap-debian13.sh`、`docs/environment-setup.md:75-85`

## 修复、测试与清理项

- [ ] **修复 smoke 脚本接口不一致**
  - `scripts/smoke_m0.py` 仍调用旧的 `/api/v1/tasks` POST/GET，而当前 API 只有 `/api/v1/contracts/{chain_id}/{address}`
  - [ ] 更新 smoke 脚本并重新跑通

- [ ] **同步设计与实现文档**
  - [ ] `docs/architecture.md` 与实际代码保持一致
  - [ ] 补写当前已实现/未实现的签名合并、状态变量、拓扑拼接、proxy、validation 行为
  - [ ] README 说明 done/compiled/partial/unverified 的含义；如 API 仍保留 confidence，明确其不再作为质量目标

- [ ] **补齐质量测试**
  - [ ] CI 安装 dev extras 并运行 `pytest`
  - [ ] 增加签名锁定、selector dispatcher、methodIdentifiers 校验测试
  - [ ] 增加 trace 事件顺序和 concrete value 注入测试
  - [ ] 增加日志、外部调用、revert data 比较测试
  - [ ] 增加局部编译和自动修复不改变签名的测试

- [ ] **清理敏感信息**
  - [ ] 删除并轮换本地被 `.gitignore` 忽略的 `server.json` 中的明文 SSH 凭据
  - [ ] 对 `docs/environment-setup.md` 中的真实服务器 IP、端口、Supabase project ref 做脱敏处理
  - [ ] 确认生产凭据只通过环境变量/密钥管理注入，不进入仓库和日志

---

## 2026-12-31 复盘补充（失败任务 `1:0x35fa…8ac2` + token 限制）

### 已验证的事实

- 失败任务：EIP-1967 代理 → 实现 14,897 B；107 functions / 57 prompts；LLM 56/57（`0x751 initialize()` 被 **4096 max_tokens 截断**，`finish_reason=length`）
- aggregate 每次都是 `compiled=False`（3 repair 轮 × 3 attempts，checkpoint 卡在 aggregate）：最终错误只剩
  `Stack too deep`（`0x937 burnShares`）+ `missing function sources: 0x751`
- 实测：同一 34 KB 源码 **加 `optimizer + viaIR` → 0 errors**；只加 optimizer 仍 stack too deep
- 实测：网关接受任意 `max_tokens`（200000 也 200）；模型上下文 **1,048,576 tokens**；
  prompt 1,212,005 tokens 时上游 400 `prompt is too long`
- `max_tokens=4096` 是我们 `packages/core/llm.py` 的默认值（已修：`19fa577` 默认不传）

### TODO

- [ ] **solc：optimizer + viaIR 兜底**
  - `compile_source` 默认 `optimizer{enabled:true,runs:200}`；报 `Stack too deep` 时自动用 `viaIR:true` 重编（已验证可解）
  - 位置：`packages/core/solc.py`、`apps/worker/stages/aggregate.py`
- [ ] **checkpoint 与失败函数解耦**
  - aggregate 失败且存在 `source 为空 / error` 的函数时，checkpoint 回退 `llm`（或对这些 func_key 单独重跑 `run_llm`）
  - 现在 attempt 2/3 从 `checkpoint=aggregate` 续跑，`run_llm` 被跳过 → `0x751` 永远空
  - 位置：`apps/worker/main.py`、`apps/worker/stages/llm.py`、`packages/core/db.py`
- [ ] **prompt 体积预算（上游 400 的原因）**
  - `build_function_prompt` 的 `tac_text` 无上限 → 出现 `prompt is too long: 1212005 tokens > 1048576 maximum`
  - 按 token 估算（≈ chars/4）限制总 prompt（如 200k）；超限按 block 截断 / 分块续写；记录 prompt_tokens
  - 位置：`packages/core/prompts.py`、`apps/worker/stages/llm.py`
- [ ] **attempt 之间换策略**
  - attempt1 普通编译 → attempt2 viaIR → attempt3 重跑失败函数 / 分块；避免 3 次重复同一个 aggregate
  - 位置：`apps/worker/main.py`、`apps/worker/stages/aggregate.py`
- [ ] **`missing function sources` 纳入修复闭环**
  - 现在是循环结束后合成的错误（无 sourceLocation）→ 永不触发修复；应在 aggregate 循环前检查并回退到 llm
- [ ] **`finish_reason=length` 处理**
  - 不设 max_tokens 后仍可能因上下文上限截断 → 记录 + 重试 / 分块
- [ ] **stack too deep 的修复提示**
  - 让 LLM 拆 internal helper / 减少局部变量（viaIR 之外的源码级修复）
- [ ] **repair 前后 diff + 回滚**
  - 同一函数连续失败说明 prompt 无效，应换策略；无改善的修复回滚
- [ ] **token/耗时统计**
  - `function_results` 已有 prompt_tokens / completion_tokens；补充耗时长、重试次数、失败率
- [ ] **前置校验**
  - 组装后如 prompt 超过上下文预算，提前告警/失败，而不是打上游 400

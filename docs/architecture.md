# llm-decompile 应用设计（MVP）

## 1. 输入输出

- 输入：`chain_id` + `contract address`
- 输出：`status = done` 时返回**可编译的 Solidity 源码**；否则返回 `pending`（带 stage/progress）
- 外部依赖：Alchemy（bytecode）、Tenderly（trace）、LLM API gateway、付费 archive RPC（回放）、**Supabase（状态存储 + 队列）**

## 2. 总体架构

```
                 ┌─────────────────┐
  client ────────► API (FastAPI)   │──► Supabase Postgres: tasks / results / events
                 └───────┬─────────┘
                         │ INSERT task (status=queued)
                         ▼
        ┌─────────────────────────────────────────────┐
        │ Worker（Debian 服务器，8C8G，单并发）          │
        │  poll: FOR UPDATE SKIP LOCKED                │
        │                                              │
        │  1 fetch_bytecode  ← Alchemy eth_getCode     │
        │  2 trace           ← Tenderly（关键具体值）   │
        │  3 heimdall        ← 签名骨架                 │
        │  4 gigahorse       ← TAC + 调用边（docker）   │
        │  5 llm + compile   ← LLM gateway + solc 修复  │
        │  6 aggregate       ← 全局状态变量 + 拼接       │
        │  7 validate        ← archive RPC debug_traceCall │
        └──────────────────┬───────────────────────────┘
                           ▼
              更新 tasks(stage/progress) → results → done
```

**关键取舍**

- **不引入 Redis / 消息队列**：`tasks` 表即队列，`FOR UPDATE SKIP LOCKED` 认领任务。
- **API 与 Worker 分离**：API 只做校验 / 建任务 / 查结果；重活（RPC、LLM、docker）都在 Worker。
- **状态统一写 Supabase**：一次任务的进度/结果/日志全在 Postgres，API 无状态，可水平扩。
- **去重**：任务 id 确定性为 `<chain_id>:<address>`（一个合约一行，天然幂等）；`code_hash` 级缓存可跨地址复用。

## 3. API（/api/v1）

鉴权：`X-API-Key: <key>`（可选，设了 API_KEY 才校验）。

**只有一个公开接口**（get-or-create：没有任务就创建，有就返回状态/结果）：

### GET /api/v1/contracts/{chain_id}/{address}

处理逻辑：

1. 校验 `chain_id` 在支持列表、地址合法 → 否则 400。
2. 任务 id 是确定性的：`'<chain_id>:<address>'`（小写），如 `1:0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2`。
3. 查 `tasks`：没有就 INSERT（`status=queued`）；有就直接返回当前状态（queued/running/done/failed）。
4. 响应统一 **200**，用 `status` 区分。

响应（pending）：

```json
{ "task_id": "1:0x6b17...", "chain_id": 1, "address": "0x6b17...",
  "status": "pending", "stage": "gigahorse", "progress": 40 }
```

响应（done）：

```json
{
  "task_id": "1:0x6b17...",
  "status": "done",
  "code_hash": "0xd0a0...",
  "bytecode_size": 3124,
  "contract_name": "Contract_0x6b17...",
  "source": "// SPDX-License-Identifier: MIT\npragma solidity ^0.8.24; ...",
  "compiled": true,
  "confidence": 0.82,
  "validation": { "passed": 3, "total": 5 }
}
```

响应（failed）：

```json
{ "task_id": "1:0x6b17...", "status": "failed",
  "error": { "code": "NO_CODE", "message": "address has no bytecode" } }
```

### GET /healthz

`{ "ok": true, "db": true }`

## 4. 任务状态机

对外 `status`：`pending` | `done` | `failed`

内部 `status` + `stage`：

| stage | progress | 做什么 | 超时 |
|---|---|---|---|
| `fetch_bytecode` | 0–10 | Alchemy `eth_getCode`，算 `code_hash`，代理检测 | 60s |
| `trace` | 10–20 | Tenderly 拉历史 trace → 关键具体值 | 2min |
| `heimdall` | 20–30 | 函数选择器 + 参数原型 | 60s |
| `gigahorse` | 30–50 | TAC + 调用边（`gigahorse-run`，单并发） | 15min |
| `assemble` | 50–60 | 组装 per-function prompt | 30s |
| `llm` | 60–80 | LLM gateway 生成 + solc 局部修复（最多 3 轮） | 15min |
| `aggregate` | 80–90 | 状态变量统一 + 拓扑拼接 + 全局编译 | 2min |
| `validate` | 90–100 | archive RPC debug_traceCall + stateOverride 差分回放 | 5min |

总 SLA ≤ 30 分钟（与 AGENTS.md 一致）。

重试策略：瞬时错误（RPC 429/超时、LLM 5xx）指数退避重试；整任务最多 2 次；
`running` 超时由 reaper 回收（`locked_at < now() - 35min` → 置回 `queued`）。

## 5. Supabase 表结构

见 `supabase/migrations/0001_init.sql`：

- `tasks`：任务 + 队列（id = `'<chain_id>:<address>'`，含 `FOR UPDATE SKIP LOCKED` 认领）
- `task_events`：阶段日志
- `bytecodes`：按 `code_hash` 缓存字节码，并记录 `is_proxy` / `impl_address` / `proxy_type` / `proxy_targets`
- **`functions`（M1）**：按函数 TAC + 函数边界（`func_key` / `name` / `selector` / `is_public` / `tac` jsonb / `tac_text`）
- **`signatures`（M1）**：selector → 签名/参数（`source` = heimdall | gigahorse）
- **`call_edges`（M1）**：内部调用边（`caller` → `callee`，含 block 偏移）
- `results`：最终源码 / ABI / 置信度 / 产物
- `function_results`：函数级中间结果（修复轮次 / token 用量）
- `validation_runs`：差分回放记录

认领任务的 SQL：

```sql
with next as (
  select id from public.tasks
  where status = 'queued'
  order by created_at
  for update skip locked
  limit 1
)
update public.tasks t
set status = 'running', stage = 'fetch_bytecode', started_at = now(),
    locked_at = now(), worker_id = $1, attempts = attempts + 1
where t.id = (select id from next)
returning *;
```

## 6. Worker 设计

- Python 3.13，单进程 asyncio；**并发 = 1**（Gigahorse 内存受限）
- 每阶段一个函数，输入/输出都是普通 dict，阶段间写 DB（可断点重试）
- 子进程调用：`/usr/local/bin/heimdall`、`/usr/local/bin/gigahorse-run`、`solc`
- 大产物（trace json / TAC csv / prompt）写 Supabase Storage，`results.artifacts` 存路径
- 配置（env）：

```
SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY        # 或 DATABASE_URL（直连 Postgres）
ALCHEMY_API_KEY, ALCHEMY_RPC_<CHAIN_ID>
TENDERLY_ACCESS_KEY, TENDERLY_ACCOUNT, TENDERLY_PROJECT
LLM_GATEWAY_URL, LLM_GATEWAY_API_KEY, LLM_MODEL
ARCHIVE_RPC_URL
WORKER_ID
```

## 7. 字节码获取（Alchemy）

- 地址 → `eth_getCode(address, "latest")`
- 结果 `0x` → `failed: NO_CODE`
- `code_hash = keccak256(bytecode)`；查 `bytecodes`/`results` 命中可跳过分析
- 代理检测与解析：
  - EIP-1167 minimal proxy，包含 EIP-1167 vanity-address 优化字节码
  - EIP-1967 implementation slot
  - EIP-1967 beacon slot → beacon `implementation()`
  - EIP-2535 Diamond loupe：`facetAddresses()` / `facetFunctionSelectors(address)`，并提供 `facetAddress(bytes4)` 查询
- 普通合约分析自身 bytecode；代理合约分析解析出的 implementation；Diamond 分析所有 facet 并按 facet 地址命名空间合并
- 只存 runtime bytecode（`eth_getCode` 返回的就是 runtime）
- 代理元数据写入 `tasks.is_proxy/proxy_type/implementation_address/beacon_address/proxy_targets` 与 `bytecodes` 缓存字段
- 代理源码不再由 LLM 生成：聚合阶段直接生成固定 `DecompiledProxy` 模板（EIP-1967/EIP-1967 beacon/EIP-1167/EIP-2535），实现源码仍由 LLM 生成并放在 `Decompiled` 合约中

## 8. 目录结构（拟）

```
llm-decompile/
├── AGENTS.md
├── docs/
│   ├── architecture.md
│   └── environment-setup.md
├── supabase/migrations/0001_init.sql
├── scripts/bootstrap-debian13.sh
├── apps/
│   ├── api/                  # FastAPI
│   │   ├── main.py
│   │   ├── routes/tasks.py
│   │   ├── db.py
│   │   └── settings.py
│   └── worker/               # 流水线
│       ├── main.py
│       ├── claim.py
│       ├── stages/
│       │   ├── fetch_bytecode.py
│       │   ├── trace.py
│       │   ├── heimdall.py
│       │   ├── gigahorse.py
│       │   ├── llm.py
│       │   ├── compile.py
│       │   ├── aggregate.py
│       │   └── validate.py
│       └── llm_client.py
├── packages/core/            # 共享模型 / 常量
├── docker-compose.yml
└── .env.example
```

## 9. 里程碑

- **M0**：SQL 迁移 + FastAPI POST/GET + Worker 认领 + Alchemy 取 bytecode + `code_hash`
- **M1**：Heimdall + Gigahorse 产物解析入库（TAC / 函数签名 / 调用边）
- **M2**：**Tenderly trace 注入（关键具体值 → prompt）** + prompt 组装 + LLM gateway + solc 局部修复 + 聚合
- **M3**：**语义验证 = debug_traceCall + stateOverride 差分回放（闭环）**：基线为链上实际执行（`debug_traceTransaction`），候选为 `debug_traceCall` + stateOverride；不一致 → diff 回传 LLM 局部修复 → 重新聚合编译 → 再验证（最多 3 轮）
- **M4**：鉴权/限流/监控/成本统计/多链

## 10. 语义验证（差分回放，M3 细节）

目标：证明反编译出的 Solidity 在历史交易上行为与原始字节码一致。

**只用 `debug_traceCall` + `stateOverride`（远程 archive RPC，单笔交易，不本地 fork）。**

```
debug_traceCall(
  { from, to, value, data, gas, gasPrice, nonce, ... },   // 原 tx 字段（eth_getTransactionByHash）
  "0x<blockNumber-1>",
  {
    "tracer": "prestateTracer",
    "tracerConfig": { "diffMode": true },
    "stateOverrides": { "<addr>": { "code": "<decompiled runtime>" } }
  }
)
```

- 一次 RPC 调用：替换目标地址 code → 模拟该笔历史交易 → 拿 trace
  （`prestateTracer(diffMode)` 给 storage diff；`callTracer` 给调用树 + logs）。
- 代理合约的 `stateOverrides` 放在 **implementation / facet 地址**，proxy 原始 runtime 保持不变；
  这样 `proxy -> delegatecall -> implementation/facet` 的 trace 结构与原链一致，storage diff 仍比较 proxy 地址。
- 基线：该 tx 的链上真实 `debug_traceTransaction` 结果（或原字节码 + stateOverride 的 `debug_traceCall`）。
- 只做**单笔交易**对比，不做多笔序列回放。
- 前提：archive RPC 的 `debug_traceCall` 支持 `stateOverrides`（购买节点时确认）。

对比项：

- 返回值 / revert reason
- logs（topic0 / topics / data）
- storage diff（只比原交易写过的槽）
- 相关账户余额变化

注意：

- 精确 pre-state 是「block N 中该 tx 之前所有 tx 执行后的状态」；若 tx 不是块内第一笔，
  `blockNumber-1` 只是近似（单笔场景可接受）。
- 反编译合约 storage layout 可能与原字节码不同 → 做槽位映射，或只比对原交易写过的槽。
- Tenderly trace 的关键具体值注入属于 M2（喂给 LLM 的输入），不是 M3。

# llm-decompile

基于 LLM 的 Solidity 反编译流水线。当前进度：**M3**（M0 + M1 + M2 + `debug_traceCall` + `stateOverride` 差分回放验证）。

## 结构

```
apps/api/          FastAPI: GET /api/v1/contracts/{chain_id}/{address}
apps/worker/       流水线 Worker（FOR UPDATE SKIP LOCKED 认领任务）
  └── stages/      fetch_bytecode → trace → heimdall → gigahorse → assemble → llm → aggregate → validate
packages/core/     配置加载、Postgres 访问、Alchemy RPC、keccak、代理检测
supabase/migrations/  表结构 SQL
docs/              architecture.md / environment-setup.md
scripts/           bootstrap-debian13.sh / smoke_m0.py
```

## 本地运行

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q

# 需要仓库根目录有 supabase.ini、alchemy.ini（已 gitignore）
.venv/bin/uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
.venv/bin/python -m apps.worker.main

.venv/bin/python scripts/smoke_m0.py http://127.0.0.1:8000 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2 1
```

## 服务器部署（Debian 13）

代码：`/opt/llm-decompile`（从 GitHub 同步），虚拟环境 `.venv`。
systemd 服务：`llm-decompile-api`（0.0.0.0:80）、`llm-decompile-worker`。

```bash
# 查看状态
systemctl status llm-decompile-api llm-decompile-worker
journalctl -u llm-decompile-worker -f

# 服务器上 API 监听 0.0.0.0:80（需云厂商把 80 映射到该 VM）
curl http://<server-ip>/healthz

# 或 SSH 隧道（未映射 80 时）
ssh -N -L 8000:127.0.0.1:80 -p 47735 root@103.236.71.18
curl http://127.0.0.1:8000/healthz
```

## 配置（环境变量优先，其次仓库根目录 ini）

| 变量 | 说明 |
|---|---|
| `DATABASE_URL` | Postgres 连接串（`db.<ref>.supabase.co` 会自动改写到 Supavisor pooler） |
| `SUPABASE_POOLER_HOST` | 默认 `aws-1-eu-west-1.pooler.supabase.com` |
| `ALCHEMY_API_KEY` | Alchemy key（也可放 `alchemy.ini` 的 `apikey=`） |
| `API_KEY` | 可选，设置后 API 要求 `X-API-Key` |
| `WORKER_POLL_INTERVAL` | 默认 2s |
| `LLM_TIMEOUT_SECONDS` | LLM gateway 单次请求超时，默认 300s（5min） |
| `LLM_RETRIES` | LLM gateway 失败重试次数，默认 3 |

## API

只有一个公开接口（get-or-create）：

- `GET /api/v1/contracts/{chain_id}/{address}` → 200，`status` = `pending` / `done` / `failed`
  - 没有任务就创建（queued）；有就返回当前状态/结果
  - 任务 id 确定性：`<chain_id>:<address>`，如 `1:0xc02a...`
- `GET /healthz` → `{"ok": true, "db": true}`

## 代理合约支持

`fetch_bytecode` 会先解析代理，再对实现合约执行 Heimdall/Gigahorse/LLM：

- EIP-1967 implementation slot
- EIP-1967 beacon（调用 beacon 的 `implementation()`）
- EIP-1167 minimal proxy（含 EIP-1167 vanity-address `PUSH1..PUSH20` 优化字节码）
- EIP-2535 Diamond loupe：`facetAddresses()`、`facetFunctionSelectors(address)`，以及 `facetAddress(bytes4)` 查询

代理本身会生成固定的 `DecompiledProxy` Solidity 模板；实现/facet 仍由 LLM 反编译为 `Decompiled`。
验证时只把候选 implementation/facet runtime 覆盖到实现地址，保留 proxy 原始 runtime，使 delegatecall trace 保持一致。

任务结果会返回 `is_proxy`、`proxy_type`、`implementation_address`、`beacon_address`、`proxy_targets`、`proxy_source`。

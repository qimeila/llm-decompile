# llm-decompile

基于 LLM 的 Solidity 反编译流水线。当前进度：**M0**（任务 API + Worker 认领 + Alchemy 取 bytecode + code_hash）。

## 结构

```
apps/api/          FastAPI: POST /api/v1/tasks, GET /api/v1/tasks/{id}, ...
apps/worker/       流水线 Worker（FOR UPDATE SKIP LOCKED 认领任务）
  └── stages/      fetch_bytecode (M0) / 后续 trace, heimdall, gigahorse, ...
packages/core/     配置加载、Postgres 访问、Alchemy RPC、keccak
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
systemd 服务：`llm-decompile-api`（127.0.0.1:8000）、`llm-decompile-worker`。

```bash
# 查看状态
systemctl status llm-decompile-api llm-decompile-worker
journalctl -u llm-decompile-worker -f

# 本机访问 API（SSH 隧道）
ssh -N -L 8000:127.0.0.1:8000 -p 47735 root@103.236.71.18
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

## API（M0）

- `POST /api/v1/tasks` `{"chain_id": 1, "address": "0x..."}` → 202 pending / 200 pending（已有活跃任务）/ 200 done（缓存命中）
- `GET /api/v1/tasks/{task_id}` → pending 带 stage/progress；done 带 code_hash/bytecode_size（M2 后有 source）
- `GET /api/v1/tasks/{task_id}/source` → done 时 `text/plain`
- `GET /api/v1/contracts/{chain_id}/{address}` → 该合约最近一个任务
- `GET /healthz`

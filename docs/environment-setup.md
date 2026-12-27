# 环境配置记录（简略）

服务器：`103.236.71.18:47735`（root），8C8G / 50G 磁盘。
目标系统：**Debian 13 (trixie)**（glibc 2.41，可运行 Heimdall 预编译二进制）。

## 结论与决策

| 项 | 决定 |
|---|---|
| 宿主机 OS | Debian 13 trixie，amd64（原 Debian 12 glibc 2.36，Heimdall 0.9.3 预编译需 ≥2.39，故重装） |
| apt 源 | 阿里云 `mirrors.aliyun.com`（默认 `ftp.us.debian.org` 极慢） |
| Docker | 阿里云 `docker-ce` 镜像源（`download.docker.com` 在国内 TLS 重置，官方脚本不可用） |
| Python 包 | 阿里云 PyPI 镜像（`files.pythonhosted.org` 超时） |
| solc | `solc-select`，装 0.4.26 / 0.5.17 / 0.6.12 / 0.7.6 / 0.8.20 / 0.8.24 / 0.8.28 / 0.8.30，默认 0.8.24 |
| Heimdall-rs | 官方预编译 0.9.3（`heimdall-linux-amd64`），装到 `/usr/local/bin/heimdall` |
| Gigahorse | 官方镜像 `ghcr.io/nevillegrech/gigahorse-toolchain:latest`（容器内 Ubuntu 22.04，宿主机无关） |
| Swap | 4G `/swapfile` + `vm.swappiness=20` |
| 其他 | git / curl / jq / build-essential / pkg-config / libssl-dev / python3-pip / unzip |

## 过程记录（Debian 12 上踩过的坑）

1. `apt-get update` 用 `ftp.us.debian.org` 卡住 → 切阿里云镜像后正常。
2. `get.docker.com` 脚本在下载 GPG key 时 `curl (35) Connection reset` → 改用阿里云 `docker-ce` 源安装（Docker 29.10.2 + Compose v5.8.1）。
3. `pip install solc-select` 从 `files.pythonhosted.org` 读超时 → 用 `-i https://mirrors.aliyun.com/pypi/simple/`。
4. Heimdall 0.9.3 预编译二进制在 Debian 12 报 `GLIBC_2.39 not found`（Debian 12 = 2.36，Ubuntu 24.04 = 2.39，Debian 13 = 2.41）→ 决定重装 Debian 13。
5. 源码编译 Heimdall 可行（需 `pkg-config` + `libssl-dev`），但仓库锁定 Rust 1.96 且官方 toolchain 下载慢；重装后直接用预编译二进制更省事。
6. Gigahorse 镜像的 deps 基础镜像是 `ubuntu:22.04`（glibc 2.35），容器自带 libc，**与宿主机 Debian 版本无关**。
7. GitHub release 二进制直连可能很慢（~10KB/s）：脚本支持 `HEIMDALL_LOCAL_FILE` 从本地 scp 传入。

## 重装后执行

```bash
# 本地上传脚本
scp -P 47735 scripts/bootstrap-debian13.sh root@103.236.71.18:/root/
# 服务器上执行（root）
bash /root/bootstrap-debian13.sh
```

可选：如 GitHub 直连慢，先在本地下载 `heimdall-linux-amd64` 再 scp 上去，
执行时指定 `HEIMDALL_LOCAL_FILE=/root/heimdall-linux-amd64 bash bootstrap-debian13.sh`。

## 验收清单

- [ ] `docker --version` / `docker compose version` 正常
- [ ] `solc --version` 输出 0.8.24（`solc-select versions` 可切换）
- [ ] `heimdall --version` 正常（不再报 GLIBC 错误）
- [ ] `docker run --rm ghcr.io/nevillegrech/gigahorse-toolchain:latest` 输出帮助
- [ ] `free -h` 可见 4G swap
- [ ] GitHub / Supabase 连通（见 2026-12-27 检查记录：均 200）

## sing-box 全局透明代理（2026-12-27 追加）

v2rayA 2.5.18 不支持 `httpupgrade` 传输，改用 sing-box：

- 版本：sing-box 1.14.11（`/usr/local/bin/sing-box`，二进制来自 GitHub release）
- 配置：`/etc/sing-box/config.json`（备份 `config.json.bak`）
  - inbound：`mixed` 127.0.0.1:2080 + `tun`（auto_route + auto_redirect + dns_mode hijack）
  - outbound：vless + httpupgrade（节点 16：82.139.236.11:45493，SNI yydsyyds.cfd，uTLS chrome）
  - DNS：ali 223.5.5.5（直连）/ remote 8.8.8.8（走 proxy，final）
  - 排除：私网段 + SSH 客户端 IP 203.168.21.30/32 + `source_port 22 → direct`
- 服务：`/etc/systemd/system/sing-box.service`，enabled + active
- v2rayA：已 disable + stop

实测：无代理环境变量下 github.com 200（~1.2s），出口 IP 82.139.236.11，
31MB release 下载 ~3–3.6 MB/s；`git ls-remote` 直连可用。

注意：SSH 客户端 IP 变动时仍有 `source_port 22` 规则兜底；若代理节点挂掉，
全局网络会断，但 SSH 仍可连（用 `systemctl stop sing-box` 恢复直连）。

## 追加安装（2026-12-27）

- Rust：rustup minimal，stable 1.101.0（`~/.cargo/bin`），`rustc`/`cargo` 可用
- Node.js 20.19.2 + npm 9.2.0（Debian 官方源）
- uv 0.14.0（pip 安装，阿里云 PyPI 镜像）
- Gigahorse 镜像：`ghcr.io/nevillegrech/gigahorse-toolchain:latest`（4GB 磁盘 / 1.18GB 压缩）
- Gigahorse 首次 Soufflé 编译：3 个 Datalog 程序 g++ -O3 并行编译约 15-20 分钟，
  峰值内存 7.6GB + 1.2GB swap（8G 机器很紧）；编译产物缓存在 `/root/.gigahorse/cache`（~69MB）
- 封装脚本 `/usr/local/bin/gigahorse-run <workdir> <contract...>`：
  ```bash
  docker run --rm -u 0:0 \
    -v /root/.gigahorse/cache:/opt/gigahorse/gigahorse-toolchain/cache \
    -v "$WORKDIR":/work -w /work \
    ghcr.io/nevillegrech/gigahorse-toolchain:latest "$@"
  ```
- 实测：489 字节测试合约，首次（含编译）~20 分钟，缓存后二次运行 ~10 秒
  （`test.hex completed in 0.01 + 7.40 + 0.81 + 0.00 secs`），输出 133 个 CSV（含 TAC_Op、HighLevelFunctionName 等）

## Supabase（2026-12-27）

- 项目 ref：`wntwymalumnuhxwyykyk`，区域 eu-west-1
- 直连 host `db.<ref>.supabase.co` 是 IPv6-only（本机/服务器均不可达）
- 走 Supavisor pooler：`aws-1-eu-west-1.pooler.supabase.com:5432`，user=`postgres.<ref>`，`sslmode=require`
- 已执行 `supabase/migrations/0001_init.sql`：6 张表（tasks / task_events / bytecodes / results / function_results / validation_runs）+ 索引 + 触发器
- 已对 6 张表开启 RLS（无 policy；service_role / SECRET_KEY 可访问，anon 不可）
- 凭据放 `supabase.ini`（SECRET_KEY / APIURL / Connection_string），不入库

## M0 部署（2026-12-27）

- 代码：`/opt/llm-decompile`（clone 自 github.com/qimeila/llm-decompile），`.venv` 安装 `-e .`
- ini：`supabase.ini` / `alchemy.ini` 已 scp 到 `/opt/llm-decompile/`（gitignore）
- systemd：
  - `llm-decompile-api.service` → `uvicorn apps.api.main:app --host 0.0.0.0 --port 80`（需 NAT 映射 80）
  - `llm-decompile-worker.service` → `python -m apps.worker.main`
- 实测：POST USDC `0xA0b8...eB48` chain 1 → 202 → worker 认领 → done
  （code_hash `0xd80d4b7c...`, bytecode_size 2186）；重复 POST 命中缓存；EOA 返回 NO_CODE

## M1 部署（2026-12-27）

- 迁移 `0002_m1_analysis.sql`：新增 `functions` / `signatures` / `call_edges` 三张表（RLS 开启）
- Worker 新增两个 stage（fetch_bytecode 之后）：
  - `heimdall`: `heimdall decompile contract.hex --skip-resolving -o <out> -n contract -t 5000`
    → 解析 `contract-abi.json`（selector + 参数类型原型）
  - `gigahorse`: `gigahorse-run <workdir> /work/contract.hex --restart`
    → 解析 `.temp/contract/out/*.csv`（TAC / 函数名 / selector / 调用边）
- **Heimdall 版本检查坑**：启动时用 1s 超时请求 `api.github.com`，走代理 ~1s 会超时 →
  已加 `/etc/hosts: 127.0.0.1 api.github.com` + 本地自签 HTTPS mock
  （`heimdall-mock-api.service`，`/usr/local/bin/heimdall-mock-api.py`，返回 `{"tag_name":"v0.9.3"}`）
- 实测（服务器）：
  - WETH `0xC02a...`：18 functions / 23 signatures / 14 call edges，~34s
  - USDC `0xA0b8...`（代理合约）：17 functions / 8 call edges，~30s

## M2 部署（2026-12-27）

- 新 ini：`etherscan.ini`（etherscan_api_key）、`llmgateway.ini`（APIURL / apikey / model / efficiency）
  —— 已加入 .gitignore，仅 scp 到服务器 `/opt/llm-decompile/`
- 迁移 `0003_m2.sql`：`traces` 表；`function_results` 加 `func_key` / `prompt`
- Worker 流水线：`fetch_bytecode → trace → heimdall → gigahorse → assemble → llm → aggregate`
  - `trace`：Etherscan v2 `txlist` → 按 selector 去重挑 8 笔 → Tenderly public trace → 摘要（storage slot 读写值 / calls）
  - `assemble`：per-function prompt（TAC + 调用关系 + 链上具体值；存储用 `_sload/_sstore` 辅助函数）
  - `llm`：LLM gateway `/v1/chat/completions`（deepseek-v4.1-flash-1214）逐函数生成
  - `aggregate`：拼 `contract Decompiled` + solc standard-json 编译 + 局部修复（最多 3 轮）
- 修复：solc 报错按 sourceLocation 映射到函数；修复 prompt 附上「同合约已生成函数签名」以对齐调用参数
- 实测 WETH：13 函数生成 → 编译失败（内部函数签名不一致）→ 2 轮修复 → **compiled=True**
  - final source 存 `results.source`，API `GET /api/v1/contracts/1/0xC02a...` 返回 done + source

## M3 部署（2026-12-27）

- 新 ini：`solidrpc.ini`（RPC_URL）——支持 `debug_traceCall` + `stateOverrides` + `prestateTracer` 的归档 RPC
  - 已加入 .gitignore，仅 scp 到服务器 `/opt/llm-decompile/`
- 新 stage `validate`（progress 90→100）：
  1. 取 `results.source` → solc 编译得 `deployedBytecode`
  2. 从 `traces` 挑最多 3 笔不同 selector 的历史交易 → Alchemy `eth_getTransactionByHash` 还原 call 对象
  3. `debug_traceCall(tx, block-1)`：baseline（原字节码） vs candidate（`stateOverrides: {合约: {code: 反编译 runtime}}`）
  4. 用 `callTracer(withLog)` 对比 error/revert、返回值、logs；`prestateTracer(diffMode)` 对比 storage diff
  5. 写 `validation_runs`，汇总 `results.validation` + `confidence = passed/total`
- `passed` = error_match && output_match && storage_match（logs_match 记录但不作为通过条件，因为 MVP 未还原事件）
- 实测：
  - WETH：2/3 通过，confidence 0.667 —— 失败那笔 output 1 vs 0，正是 `func_0x68c` 返回值 bug
  - USDC：3/3 通过，confidence 1.0
- 修复：EIP-1559 交易不能同时传 `gasPrice` 与 `maxFeePerGas`（build_call 已处理）；block number int 转换


## M3 闭环修复（2026-12-27 追加）

- 基线改为 `debug_traceTransaction(tx_hash)`（实际链上执行结果），候选仍是 `debug_traceCall(tx, block-1)` + `stateOverrides(code=反编译)`
- validate 设 `MAX_VALIDATE_TXS=8`（按 selector 去重，WETH 取到 6 笔：approve/deposit/transfer/withdraw + 2 个 fallback 调用）
- **验证失败 → 闭环修复**：diff（actual vs candidate 的 output/error/storage）回传 LLM → 修 entry 函数 + 直接 callee（`call_edges`）→ `run_aggregate` 重建+编译 → 再验证；`MAX_VALIDATE_ROUNDS=3`
- 实测 WETH：round0 5/6（transfer 失败）→ LLM 修 `0x370` / `0x68c` → round1 **6/6，confidence=1.0**
- 注意：修复是局部（transfer 改成传 arg3=1）→ 未出现在验证样本里的 `transferFrom` 仍可能返回 false；提示需要更大 tx 覆盖

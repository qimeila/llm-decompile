"""Settings loader: env vars first, then supabase.ini / alchemy.ini in repo root."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import unquote, urlparse

try:
    from psycopg.conninfo import make_conninfo
except Exception:  # pragma: no cover - psycopg 未安装时仍可导入纯配置
    def make_conninfo(**kwargs):  # type: ignore
        return " ".join(f"{k}={v}" for k, v in kwargs.items())

REPO_ROOT = Path(__file__).resolve().parents[2]

# Alchemy 网络域名（chain_id -> subdomain）
ALCHEMY_NETWORKS: Dict[int, str] = {
    1: "eth-mainnet",
    11155111: "eth-sepolia",
    137: "polygon-mainnet",
    80002: "polygon-amoy",
    42161: "arb-mainnet",
    421614: "arb-sepolia",
    10: "opt-mainnet",
    11155420: "opt-sepolia",
    8453: "base-mainnet",
    84532: "base-sepolia",
    56: "bnb-mainnet",
    43114: "avax-mainnet",
}

# Supabase 直连 db.<ref>.supabase.co 是 IPv6-only；默认改写到的 Supavisor pooler
DEFAULT_SUPABASE_POOLER_HOST = "aws-1-eu-west-1.pooler.supabase.com"


def _read_kv(path: Path) -> Dict[str, str]:
    """读取 key=value 形式的 ini（无 section）。"""
    out: Dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip()
    return out


@dataclass(frozen=True)
class Settings:
    supabase_url: str
    supabase_secret_key: str
    database_url: str
    alchemy_api_key: str
    worker_id: str
    poll_interval: float = 2.0
    api_key: str = ""
    # M2: tx 发现 + trace + LLM gateway
    etherscan_api_key: str = ""
    llm_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_efficiency: str = ""
    llm_timeout: float = 300.0
    llm_retries: int = 3
    solid_rpc_url: str = ""

    def alchemy_rpc_url(self, chain_id: int) -> str:
        network = ALCHEMY_NETWORKS.get(chain_id)
        if not network:
            raise ValueError("unsupported chain_id: %s" % chain_id)
        return "https://%s.g.alchemy.com/v2/%s" % (network, self.alchemy_api_key)


def resolve_database_url(connection_string: str, pooler_host: str = DEFAULT_SUPABASE_POOLER_HOST) -> str:
    """把 Supabase 直连 URL 改写成 Supavisor pooler 的 conninfo 串。

    - db.<ref>.supabase.co（IPv6-only） -> <pooler_host>:5432，user=postgres.<ref>
    - 其它形式原样返回
    """
    if not connection_string:
        return connection_string
    parsed = urlparse(connection_string)
    if not parsed.hostname:
        return connection_string  # 已经是 conninfo 串

    host = parsed.hostname
    user = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    dbname = (parsed.path or "/postgres").lstrip("/") or "postgres"

    if host.startswith("db.") and pooler_host:
        parts = host.split(".")
        ref = parts[1] if len(parts) > 1 else parts[0]
        host = pooler_host
        user = "postgres.%s" % ref

    return make_conninfo(
        host=host,
        port=parsed.port or 5432,
        dbname=dbname,
        user=user,
        password=password,
        sslmode="require",
    )


def load_settings(root: Optional[Path] = None) -> Settings:
    root = root or Path(os.environ.get("LLM_DECOMPILE_ROOT", str(REPO_ROOT)))
    sb = _read_kv(root / "supabase.ini")
    al = _read_kv(root / "alchemy.ini")

    es = _read_kv(root / "etherscan.ini")
    lg = _read_kv(root / "llmgateway.ini")

    supabase_url = os.environ.get("SUPABASE_URL") or sb.get("APIURL", "")
    secret_key = os.environ.get("SUPABASE_SECRET_KEY") or sb.get("SECRET_KEY", "")
    connection_string = os.environ.get("DATABASE_URL") or sb.get("Connection_string", "")
    pooler_host = os.environ.get("SUPABASE_POOLER_HOST") or sb.get("POOLER_HOST") or DEFAULT_SUPABASE_POOLER_HOST

    alchemy_key = os.environ.get("ALCHEMY_API_KEY") or al.get("apikey", "")
    worker_id = os.environ.get("WORKER_ID") or "worker-%s-%s" % (os.uname().nodename, os.getpid())
    poll_interval = float(os.environ.get("WORKER_POLL_INTERVAL", "2"))
    api_key = os.environ.get("API_KEY", "")

    etherscan_key = os.environ.get("ETHERSCAN_API_KEY") or es.get("etherscan_api_key", "")
    llm_url = os.environ.get("LLM_GATEWAY_URL") or lg.get("APIURL", "")
    llm_key = os.environ.get("LLM_GATEWAY_API_KEY") or lg.get("apikey", "")
    llm_model = os.environ.get("LLM_MODEL") or lg.get("model", "")
    llm_eff = os.environ.get("LLM_EFFICIENCY") or lg.get("efficiency", "")
    llm_timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS") or lg.get("timeout", "300"))
    llm_retries = int(os.environ.get("LLM_RETRIES") or lg.get("retries", "3"))
    sr = _read_kv(root / "solidrpc.ini")
    solid_rpc_url = os.environ.get("SOLID_RPC_URL") or sr.get("RPC_URL", "")

    return Settings(
        supabase_url=supabase_url,
        supabase_secret_key=secret_key,
        database_url=resolve_database_url(connection_string, pooler_host),
        alchemy_api_key=alchemy_key,
        worker_id=worker_id,
        poll_interval=poll_interval,
        api_key=api_key,
        etherscan_api_key=etherscan_key,
        llm_url=llm_url,
        llm_api_key=llm_key,
        llm_model=llm_model,
        llm_efficiency=llm_eff,
        llm_timeout=llm_timeout,
        llm_retries=llm_retries,
        solid_rpc_url=solid_rpc_url,
    )

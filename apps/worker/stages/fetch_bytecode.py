"""Stage 1: fetch runtime bytecode and resolve supported proxy implementations."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from packages.core.db import Database
from packages.core.keccak import hex_to_bytes, keccak256_hex
from packages.core.proxy import ProxyInfo, detect_proxy
from packages.core.rpc import AlchemyClient
from packages.core.templates import proxy_template_info

STAGE = "fetch_bytecode"


class NoCodeError(Exception):
    pass


class ProxyResolutionError(RuntimeError):
    pass


@dataclass
class AnalysisTarget:
    address: str
    bytecode: str
    code_hash: str
    role: str = "self"
    selectors: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "address": self.address,
            "code_hash": self.code_hash,
            "role": self.role,
            "selectors": list(self.selectors),
        }


@dataclass
class FetchResult:
    code_hash: str
    bytecode: str
    size: int
    is_proxy: bool
    proxy_type: Optional[str]
    implementation_address: Optional[str]
    beacon_address: Optional[str]
    proxy_targets: List[Dict[str, Any]]
    analysis_targets: List[AnalysisTarget]
    proxy: Dict[str, Any]

    @property
    def analysis_code_hash(self) -> Optional[str]:
        if len(self.analysis_targets) == 1:
            return self.analysis_targets[0].code_hash
        return None


def _decode_code(rpc: AlchemyClient, chain_id: int, address: str) -> Optional[str]:
    code = rpc.get_code(chain_id, address)
    if not isinstance(code, str) or not code or code.lower() == "0x":
        return None
    return code


def run_fetch_bytecode(db: Database, rpc: AlchemyClient, task: Dict[str, Any]) -> FetchResult:
    """Fetch runtime bytecode, detect proxies, and resolve implementation targets."""
    task_id = str(task["id"])
    chain_id = int(task["chain_id"])
    address = str(task["address"]).lower()
    db.update_stage(task_id, STAGE, 5)
    db.add_event(task_id, STAGE, "info", "fetching bytecode from Alchemy")

    code = _decode_code(rpc, chain_id, address)
    if code is None:
        raise NoCodeError("address has no bytecode: %s" % address)

    code_bytes = hex_to_bytes(code)
    code_hash = keccak256_hex(code_bytes)
    size = len(code_bytes)

    info: ProxyInfo = detect_proxy(rpc, chain_id, address, code)
    proxy_errors = list(info.errors)
    resolved_targets: List[Dict[str, Any]] = []
    analysis_targets: List[AnalysisTarget] = []

    if info.is_proxy:
        for target in info.targets:
            target_address = str(target.get("address") or "").lower()
            if not target_address:
                continue
            target_code = _decode_code(rpc, chain_id, target_address)
            if target_code is None:
                proxy_errors.append("resolved target has no bytecode: %s" % target_address)
                continue
            target_bytes = hex_to_bytes(target_code)
            target_hash = keccak256_hex(target_bytes)
            target_size = len(target_bytes)
            db.save_bytecode(target_hash, chain_id, target_address, target_code, target_size)
            resolved_targets.append({
                "address": target_address,
                "role": target.get("role") or "implementation",
                "selectors": list(target.get("selectors") or []),
                "code_hash": target_hash,
                "size": target_size,
            })
            analysis_targets.append(AnalysisTarget(
                address=target_address,
                bytecode=target_code,
                code_hash=target_hash,
                role=target.get("role") or "implementation",
                selectors=list(target.get("selectors") or []),
            ))
        if not analysis_targets:
            # Persist what we learned, but do not silently decompile the proxy stub.
            db.save_bytecode(
                code_hash, chain_id, address, code, size,
                is_proxy=True, impl_address=info.implementation_address,
                beacon_address=info.beacon_address,
                proxy_type=info.proxy_type, proxy_targets=resolved_targets,
            )
            db.set_code_hash(task_id, code_hash)
            db.set_proxy_info(
                task_id, True, info.proxy_type, info.implementation_address,
                info.beacon_address, resolved_targets, None,
            )
            raise ProxyResolutionError(
                "proxy detected (%s) but no implementation/facet bytecode was resolved: %s"
                % (info.proxy_type, "; ".join(proxy_errors)[:500])
            )
    else:
        analysis_targets = [AnalysisTarget(
            address=address, bytecode=code, code_hash=code_hash, role="self",
        )]

    proxy_payload = info.as_dict()
    proxy_payload["resolved_targets"] = resolved_targets
    proxy_payload["analysis_targets"] = [t.as_dict() for t in analysis_targets]
    proxy_payload["errors"] = proxy_errors
    proxy_payload["template"] = proxy_template_info(info.as_dict())
    if info.is_proxy:
        db.add_event(task_id, STAGE, "info",
                     "proxy detected: %s -> %d analysis target(s)" % (
                         info.proxy_type or "unknown", len(analysis_targets)),
                     {"proxy": proxy_payload})

    db.save_bytecode(
        code_hash, chain_id, address, code, size,
        is_proxy=info.is_proxy,
        impl_address=info.implementation_address,
        beacon_address=info.beacon_address,
        proxy_type=info.proxy_type,
        proxy_targets=resolved_targets,
    )
    db.set_code_hash(task_id, code_hash)
    db.set_proxy_info(
        task_id,
        is_proxy=info.is_proxy,
        proxy_type=info.proxy_type,
        implementation_address=info.implementation_address,
        beacon_address=info.beacon_address,
        proxy_targets=resolved_targets,
        analysis_code_hash=(analysis_targets[0].code_hash if len(analysis_targets) == 1 else None),
    )
    db.update_stage(task_id, STAGE, 10)
    db.add_event(
        task_id, STAGE, "info",
        "bytecode fetched: %d bytes, code_hash=%s, proxy=%s targets=%d" % (
            size, code_hash, info.proxy_type or "none", len(analysis_targets),
        ),
        {"proxy": proxy_payload},
    )
    return FetchResult(
        code_hash=code_hash,
        bytecode=code,
        size=size,
        is_proxy=info.is_proxy,
        proxy_type=info.proxy_type,
        implementation_address=info.implementation_address,
        beacon_address=info.beacon_address,
        proxy_targets=resolved_targets,
        analysis_targets=analysis_targets,
        proxy=proxy_payload,
    )

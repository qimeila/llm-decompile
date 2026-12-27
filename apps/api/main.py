"""llm-decompile HTTP API (M0).

只有一个公开接口：GET /api/v1/contracts/{chain_id}/{address}
—— get-or-create 任务并返回 pending / done / failed。
"""
from __future__ import annotations

import re
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from apps.api.views import build_task_response
from packages.core.config import ALCHEMY_NETWORKS, Settings, load_settings
from packages.core.db import Database

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


def normalize_address(value: str) -> str:
    value = value.strip().lower()
    if not ADDRESS_RE.match(value):
        raise ValueError("invalid address: expected 0x + 40 hex chars")
    return value


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = load_settings()
    app.state.settings = settings
    app.state.db = Database(settings.database_url)
    yield
    app.state.db.close()


app = FastAPI(title="llm-decompile", version="0.1.0", lifespan=lifespan)


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _db(request: Request) -> Database:
    return request.app.state.db


def require_api_key(request: Request, x_api_key: Optional[str] = Header(default=None)) -> None:
    expected = _settings(request).api_key
    if expected and x_api_key != expected:
        raise HTTPException(status_code=401, detail="invalid api key")


def _response_for_task(db: Database, task: Dict[str, Any]) -> Dict[str, Any]:
    result = db.get_result(str(task["id"])) if task.get("status") == "done" else None
    bytecode = db.get_bytecode(task["code_hash"]) if task.get("code_hash") else None
    return build_task_response(task, result, bytecode)


@app.get("/api/v1/contracts/{chain_id}/{address}")
def get_contract(chain_id: int, address: str, request: Request,
                 _: None = Depends(require_api_key)) -> Dict[str, Any]:
    """Get-or-create：没有任务就建（queued），有就返回当前状态/结果。"""
    if chain_id not in ALCHEMY_NETWORKS:
        raise HTTPException(status_code=400, detail="unsupported chain_id: %s" % chain_id)
    try:
        addr = normalize_address(address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    db = _db(request)
    task, _created = db.get_or_create_task(chain_id, addr)
    return _response_for_task(db, task)


@app.get("/healthz")
def healthz(request: Request) -> Any:
    try:
        _db(request).health()
    except Exception:
        return JSONResponse(content={"ok": False, "db": False}, status_code=503)
    return {"ok": True, "db": True}

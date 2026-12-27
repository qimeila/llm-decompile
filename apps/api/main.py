"""llm-decompile HTTP API (M0)."""
from __future__ import annotations

import re
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, field_validator

from apps.api.views import build_task_response
from packages.core.config import ALCHEMY_NETWORKS, Settings, load_settings
from packages.core.db import Database

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


class CreateTaskRequest(BaseModel):
    chain_id: int
    address: str

    @field_validator("address")
    @classmethod
    def _validate_address(cls, value: str) -> str:
        value = value.strip()
        if not ADDRESS_RE.match(value):
            raise ValueError("invalid address: expected 0x + 40 hex chars")
        return value.lower()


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


@app.post("/api/v1/tasks")
def create_task(payload: CreateTaskRequest, request: Request,
                _: None = Depends(require_api_key)) -> Any:
    if payload.chain_id not in ALCHEMY_NETWORKS:
        raise HTTPException(status_code=400, detail="unsupported chain_id: %s" % payload.chain_id)

    db = _db(request)

    active = db.find_active_task(payload.chain_id, payload.address)
    if active is not None:
        return _response_for_task(db, active)

    done = db.find_latest_done_task(payload.chain_id, payload.address)
    if done is not None:
        return _response_for_task(db, done)

    task, created = db.create_task(payload.chain_id, payload.address)
    body = _response_for_task(db, task)
    if created:
        return JSONResponse(content=body, status_code=202)
    return body


@app.get("/api/v1/tasks/{task_id}")
def get_task(task_id: UUID, request: Request, _: None = Depends(require_api_key)) -> Dict[str, Any]:
    db = _db(request)
    task = db.get_task(str(task_id))
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return _response_for_task(db, task)


@app.get("/api/v1/tasks/{task_id}/source")
def get_task_source(task_id: UUID, request: Request, _: None = Depends(require_api_key)) -> PlainTextResponse:
    db = _db(request)
    task = db.get_task(str(task_id))
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if task.get("status") != "done":
        raise HTTPException(status_code=409, detail="task not finished")
    result = db.get_result(str(task_id))
    if not result or not result.get("source"):
        raise HTTPException(status_code=404, detail="source not available")
    return PlainTextResponse(result["source"])


@app.get("/api/v1/contracts/{chain_id}/{address}")
def get_contract(chain_id: int, address: str, request: Request,
                 _: None = Depends(require_api_key)) -> Dict[str, Any]:
    addr = address.strip().lower()
    if not ADDRESS_RE.match(addr):
        raise HTTPException(status_code=400, detail="invalid address")
    db = _db(request)
    task = db.latest_task_for_contract(chain_id, addr)
    if task is None:
        raise HTTPException(status_code=404, detail="no task for contract")
    return _response_for_task(db, task)


@app.get("/healthz")
def healthz(request: Request) -> Any:
    try:
        _db(request).health()
    except Exception:
        return JSONResponse(content={"ok": False, "db": False}, status_code=503)
    return {"ok": True, "db": True}

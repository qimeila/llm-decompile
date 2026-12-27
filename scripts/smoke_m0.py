#!/usr/bin/env python3
"""M0 smoke test: POST task -> poll -> print final state.

Usage:
    python scripts/smoke_m0.py [base_url] [address] [chain_id]
"""
from __future__ import annotations

import json
import os
import sys
import time

import httpx

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
address = sys.argv[2] if len(sys.argv) > 2 else "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"
chain_id = int(sys.argv[3]) if len(sys.argv) > 3 else 1

headers = {}
if os.environ.get("API_KEY"):
    headers["X-API-Key"] = os.environ["API_KEY"]

with httpx.Client(base_url=base, timeout=30, headers=headers) as client:
    resp = client.post("/api/v1/tasks", json={"chain_id": chain_id, "address": address})
    print("POST", resp.status_code, resp.json())
    body = resp.json()
    task_id = body["task_id"]

    for _ in range(60):
        if body.get("status") in ("done", "failed"):
            break
        time.sleep(2)
        r = client.get("/api/v1/tasks/%s" % task_id)
        body = r.json()
        print("GET", r.status_code, {k: body.get(k) for k in ("status", "stage", "progress")})

    print("final:", json.dumps(body, ensure_ascii=False, indent=1)[:800])

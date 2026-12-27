#!/usr/bin/env python3
"""执行一个 .sql 文件到 Supabase（读仓库根目录 supabase.ini 的连接串，自动改写 pooler）。

Usage: python scripts/db_exec.py supabase/migrations/0002_m1_analysis.sql
"""
from __future__ import annotations

import sys
from pathlib import Path

from psycopg import connect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from packages.core.config import load_settings  # noqa: E402


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: db_exec.py <file.sql>")
        raise SystemExit(1)
    sql = Path(sys.argv[1]).read_text(encoding="utf-8")
    settings = load_settings(ROOT)
    with connect(settings.database_url, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
    print("OK:", sys.argv[1])


if __name__ == "__main__":
    main()

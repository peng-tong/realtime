"""应用医院 ops 迁移并打印 appointments 表结构。

仅用于本地/演示环境：通过项目 .env 读取 HOSPITAL_OPS_DSN，
执行 deploy/hospital/migrations 下指定的 SQL 文件。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import psycopg

from realtime_assistant.config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply a hospital ops migration")
    parser.add_argument("sql_file", help="Path to the .sql migration file")
    args = parser.parse_args()

    settings = get_settings()
    if not settings.hospital_ops_dsn:
        raise SystemExit("HOSPITAL_OPS_DSN is not configured")

    sql = Path(args.sql_file).read_text(encoding="utf-8")
    with psycopg.connect(settings.hospital_ops_dsn) as conn:
        conn.execute(sql)
        print(f"applied: {args.sql_file}")
        rows = conn.execute(
            """
            select column_name, data_type, is_nullable
            from information_schema.columns
            where table_schema = 'ops' and table_name = 'appointments'
            order by ordinal_position
            """
        ).fetchall()
        print("ops.appointments:")
        for name, data_type, nullable in rows:
            print(f"  {name:<24} {data_type:<18} null={nullable}")
        print("constraints:")
        for name, definition in conn.execute(
            """
            select conname, pg_get_constraintdef(oid)
            from pg_constraint
            where conrelid = 'ops.appointments'::regclass
            order by conname
            """
        ).fetchall():
            print(f"  {name}: {definition}")
        print("indexes:")
        for name, definition in conn.execute(
            """
            select indexname, indexdef
            from pg_indexes
            where schemaname = 'ops' and tablename = 'appointments'
            order by indexname
            """
        ).fetchall():
            print(f"  {name}: {definition}")
        count = conn.execute("select count(*) from ops.appointments").fetchone()[0]
        print(f"appointments rows: {count}")


if __name__ == "__main__":
    main()

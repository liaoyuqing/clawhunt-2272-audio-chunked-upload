"""PostgreSQL 16 结构自检：确认迁移后表、索引、部分唯一索引都按预期存在。

用法（连接串只从环境变量读取，命令行不留明文）：
  set DATABASE_URL=postgresql+psycopg://<user>:<pwd>@<host>:<port>/<db>?options=-csearch_path%3D<schema>
  python scripts/pg16_check.py

输出直接写 docs/checks/pg16-schema.log，作为「迁移在 PG16 上真的跑过」的证据。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text  # noqa: E402

EXPECTED_TABLES = [
    "alembic_version",
    "iam_users",
    "ip_audio_files",
    "ip_audio_upload_parts",
    "ip_audio_uploads",
    "ip_projects",
]

EXPECTED_INDEXES = {
    "uq_ip_audio_files_project_sha256_live": "UNIQUE",
    "ix_ip_audio_files_project": "btree",
    "ix_ip_audio_uploads_pending": "btree",
    "uq_ip_audio_upload_parts_no": "UNIQUE",
}


def main() -> int:
    url = os.getenv("DATABASE_URL")
    if not url:
        print("请先设置 DATABASE_URL")
        return 2
    schema = os.getenv("PG_SCHEMA", "s2272mig")
    engine = create_engine(url)
    lines: list[str] = []
    with engine.connect() as conn:
        version = conn.execute(text("select version()")).fetchone()[0]
        lines.append(f"server={version.split(',')[0]}")
        tables = [
            row[0]
            for row in conn.execute(
                text("select tablename from pg_tables where schemaname = :s order by 1"), {"s": schema}
            )
        ]
        lines.append("tables=" + ",".join(tables))
        missing_tables = [name for name in EXPECTED_TABLES if name not in tables]
        lines.append(f"missing_tables={missing_tables or 'none'}")

        indexes = {
            row[0]: row[1]
            for row in conn.execute(
                text("select indexname, indexdef from pg_indexes where schemaname = :s order by 1"),
                {"s": schema},
            )
        }
        for name, expect in EXPECTED_INDEXES.items():
            definition = indexes.get(name, "<missing>")
            ok = expect in definition
            lines.append(f"index {name}: {'OK' if ok else 'MISSING'} :: {definition}")
        rev = conn.execute(text("select version_num from alembic_version")).fetchone()
        lines.append(f"alembic_head={rev[0] if rev else 'none'}")

    engine.dispose()
    text_out = "\n".join(lines) + "\n"
    print(text_out)
    target = ROOT / "docs" / "checks" / "pg16-schema.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text_out, encoding="utf-8")
    return 0 if not missing_tables and "MISSING" not in text_out else 1


if __name__ == "__main__":
    raise SystemExit(main())

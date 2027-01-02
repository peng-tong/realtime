from __future__ import annotations

import argparse
import json
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from realtime_assistant.config import get_settings
from realtime_assistant.hospital.embeddings import DashScopeEmbedder, HashEmbedder, vector_literal

ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = ROOT / "data" / "hospital"
MIGRATION_DIR = ROOT / "deploy" / "hospital" / "migrations"


def _read_json(name: str) -> Any:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def chunk_text(text: str, *, size: int = 500, overlap: int = 80) -> list[str]:
    paragraphs = [item.strip() for item in text.splitlines() if item.strip()]
    chunks: list[str] = []
    buffer = ""
    for paragraph in paragraphs:
        if buffer and len(buffer) + len(paragraph) + 1 > size:
            chunks.append(buffer)
            buffer = buffer[-overlap:] + "\n" + paragraph
        else:
            buffer = f"{buffer}\n{paragraph}".strip() if buffer else paragraph
    if buffer:
        chunks.append(buffer)
    return chunks or [text[:size]]


def _run_migration(dsn: str, filename: str) -> None:
    sql = (MIGRATION_DIR / filename).read_text(encoding="utf-8")
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        conn.execute(sql)


def seed_ops(ops_dsn: str) -> dict[str, int]:
    hospital = _read_json("hospital.json")
    departments = _read_json("departments.json")
    doctors = _read_json("doctors.json")

    with psycopg.connect(ops_dsn, row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute(
                """
                insert into ops.hospital (
                    id, name, address, phone, emergency_phone, hours, notice, updated_at
                ) values (1, %s, %s, %s, %s, %s, %s, now())
                on conflict (id) do update set
                    name = excluded.name,
                    address = excluded.address,
                    phone = excluded.phone,
                    emergency_phone = excluded.emergency_phone,
                    hours = excluded.hours,
                    notice = excluded.notice,
                    updated_at = now()
                """,
                (
                    hospital["name"],
                    hospital["address"],
                    hospital["phone"],
                    hospital["emergency_phone"],
                    hospital["hours"],
                    hospital["notice"],
                ),
            )

            for department in departments:
                conn.execute(
                    """
                    insert into ops.departments (
                        code, name, aliases, symptom_keywords, description,
                        location, phone, hours, emergency, age_min, age_max, active
                    ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true)
                    on conflict (code) do update set
                        name = excluded.name,
                        aliases = excluded.aliases,
                        symptom_keywords = excluded.symptom_keywords,
                        description = excluded.description,
                        location = excluded.location,
                        phone = excluded.phone,
                        hours = excluded.hours,
                        emergency = excluded.emergency,
                        age_min = excluded.age_min,
                        age_max = excluded.age_max,
                        active = true
                    """,
                    (
                        department["code"],
                        department["name"],
                        department["aliases"],
                        department["symptom_keywords"],
                        department["description"],
                        department["location"],
                        department["phone"],
                        department["hours"],
                        department["emergency"],
                        department["age_min"],
                        department["age_max"],
                    ),
                )

            department_ids = {
                row["code"]: row["id"]
                for row in conn.execute("select id, code from ops.departments").fetchall()
            }
            for doctor in doctors:
                conn.execute(
                    """
                    insert into ops.doctors (
                        code, name, title, department_id, specialties, profile, languages, active
                    ) values (%s, %s, %s, %s, %s, %s, %s, true)
                    on conflict (code) do update set
                        name = excluded.name,
                        title = excluded.title,
                        department_id = excluded.department_id,
                        specialties = excluded.specialties,
                        profile = excluded.profile,
                        languages = excluded.languages,
                        active = true
                    """,
                    (
                        doctor["code"],
                        doctor["name"],
                        doctor["title"],
                        department_ids[doctor["department_code"]],
                        doctor["specialties"],
                        doctor["profile"],
                        doctor["languages"],
                    ),
                )

            doctor_ids = {
                row["code"]: row["id"]
                for row in conn.execute("select id, code from ops.doctors").fetchall()
            }
            schedule_rows: list[tuple[Any, ...]] = []
            for doctor in doctors:
                registration_type = "专家号" if doctor["title"] != "主治医师" else "普通号"
                fee = (
                    50
                    if doctor["title"] == "主任医师"
                    else 40
                    if doctor["title"] == "副主任医师"
                    else 20
                )
                for day_offset in range(14):
                    clinic_date = date.today() + timedelta(days=day_offset)
                    for start_time in (time(9, 0), time(10, 30), time(14, 0), time(15, 30)):
                        end_time = (
                            time(start_time.hour, start_time.minute + 20)
                            if start_time.minute < 40
                            else time(start_time.hour + 1, start_time.minute - 20)
                        )
                        schedule_rows.append(
                            (
                                doctor_ids[doctor["code"]],
                                department_ids[doctor["department_code"]],
                                clinic_date,
                                start_time,
                                end_time,
                                registration_type,
                                fee,
                            )
                        )
            conn.cursor().executemany(
                """
                insert into ops.clinic_schedules (
                    doctor_id, department_id, clinic_date, start_time, end_time,
                    registration_type, fee, capacity, remaining, active
                ) values (%s, %s, %s, %s, %s, %s, %s, 4, 4, true)
                on conflict (doctor_id, clinic_date, start_time, registration_type)
                do nothing
                """,
                schedule_rows,
            )

    return {
        "hospital": 1,
        "departments": len(departments),
        "doctors": len(doctors),
        "schedules_checked": len(schedule_rows),
    }


def seed_kb(kb_dsn: str, embedder: Any) -> dict[str, int]:
    documents = _read_json("knowledge.json")
    chunk_count = 0
    with psycopg.connect(kb_dsn, row_factory=dict_row) as conn:
        with conn.transaction():
            for document in documents:
                row = conn.execute(
                    """
                    insert into kb.documents (
                        source_id, title, category, department_code, source,
                        version, status, content, metadata
                    ) values (%s, %s, %s, %s, '模拟知识库', 1, 'active', %s, %s)
                    on conflict (source_id) do update set
                        title = excluded.title,
                        category = excluded.category,
                        department_code = excluded.department_code,
                        content = excluded.content,
                        metadata = excluded.metadata,
                        status = 'active',
                        updated_at = now()
                    returning id
                    """,
                    (
                        document["source_id"],
                        document["title"],
                        document["category"],
                        document.get("department_code"),
                        document["content"],
                        Jsonb({"demo": True}),
                    ),
                ).fetchone()
                document_id = row["id"]
                conn.execute("delete from kb.chunks where document_id = %s", (document_id,))
                chunks = chunk_text(document["content"])
                vectors = embedder.embed(chunks)
                for chunk_no, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
                    conn.execute(
                        """
                        insert into kb.chunks (
                            document_id, chunk_no, content, embedding, metadata
                        ) values (%s, %s, %s, %s::vector, %s)
                        """,
                        (
                            document_id,
                            chunk_no,
                            chunk,
                            vector_literal(vector),
                            Jsonb({"demo": True, "category": document["category"]}),
                        ),
                    )
                    chunk_count += 1
    return {"documents": len(documents), "chunks": chunk_count}


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the fictional hospital demo database")
    parser.add_argument(
        "--hash-embeddings",
        action="store_true",
        help="Use deterministic local embeddings instead of DashScope",
    )
    args = parser.parse_args()
    settings = get_settings()
    if not settings.hospital_ops_dsn or not settings.hospital_kb_dsn:
        raise SystemExit("HOSPITAL_OPS_DSN and HOSPITAL_KB_DSN are required")
    should_hash = (
        args.hash_embeddings
        or settings.hospital_embedding_provider == "hash"
        or (
            settings.hospital_embedding_provider == "auto"
            and not settings.resolved_hospital_embedding_api_key
        )
    )
    if should_hash:
        embedder: Any = HashEmbedder(settings.hospital_embedding_dim)
    else:
        embedding_api_key = settings.resolved_hospital_embedding_api_key
        if not embedding_api_key:
            raise SystemExit(
                "HOSPITAL_EMBEDDING_API_KEY or DASHSCOPE_API_KEY is required for embedding"
            )
        embedder = DashScopeEmbedder(
            api_key=embedding_api_key,
            base_url=settings.hospital_embedding_base_url,
            model=settings.hospital_embedding_model,
            dimensions=settings.hospital_embedding_dim,
        )

    _run_migration(settings.hospital_ops_dsn, "ops.sql")
    _run_migration(settings.hospital_kb_dsn, "kb.sql")
    ops_counts = seed_ops(settings.hospital_ops_dsn)
    kb_counts = seed_kb(settings.hospital_kb_dsn, embedder)
    print(json.dumps({"ops": ops_counts, "kb": kb_counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()


from __future__ import annotations

import hashlib
import json
import secrets
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from realtime_assistant.hospital.cache import TTLCache
from realtime_assistant.hospital.crypto import (
    FieldCipher,
    decrypt_phone,
    encrypt_phone,
    mask_name,
    mask_phone,
)
from realtime_assistant.hospital.embeddings import vector_literal

_CLINIC_TIMEZONE = ZoneInfo("Asia/Shanghai")


class HospitalRepository:
    def __init__(
        self,
        *,
        ops_dsn: str,
        kb_dsn: str,
        embedder: Any,
        field_cipher: FieldCipher | None = None,
    ) -> None:
        self._cipher = field_cipher
        self._ops_pool = ConnectionPool(
            conninfo=ops_dsn,
            min_size=1,
            max_size=4,
            check=ConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "autocommit": True},
            open=False,
        )
        self._kb_pool = ConnectionPool(
            conninfo=kb_dsn,
            min_size=1,
            max_size=4,
            check=ConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "autocommit": True},
            open=False,
        )
        self._embedder = embedder
        self._static_cache = TTLCache(maxsize=256, ttl=300.0)
        self._availability_cache = TTLCache(maxsize=128, ttl=5.0)
        self._knowledge_cache = TTLCache(maxsize=128, ttl=120.0)
        self._last_expiry_check = 0.0

    def _ops(self):
        if self._ops_pool.closed:
            self._ops_pool.open()
        return self._ops_pool.connection()

    def _kb(self):
        if self._kb_pool.closed:
            self._kb_pool.open()
        return self._kb_pool.connection()

    @contextmanager
    def _invalidate_availability_on_exit(self):
        try:
            yield
        finally:
            self._invalidate_availability()

    def _invalidate_availability(self) -> None:
        self._availability_cache.clear()

    def close(self) -> None:
        self._ops_pool.close()
        self._kb_pool.close()
        closer = getattr(self._embedder, "close", None)
        if closer:
            closer()

    def health(self) -> dict[str, Any]:
        with self._ops() as conn:
            ops_ok = conn.execute("select 1 as ok").fetchone()["ok"] == 1
        with self._kb() as conn:
            kb_ok = conn.execute("select 1 as ok").fetchone()["ok"] == 1
        return {"ops": ops_ok, "kb": kb_ok}

    def get_hospital(self) -> dict[str, Any]:
        key = ("hospital",)
        cached = self._static_cache.get(key)
        if cached is not None:
            return cached
        with self._ops() as conn:
            row = conn.execute("select * from ops.hospital where id = 1").fetchone()
        result = dict(row) if row else {}
        self._static_cache.set(key, result)
        return result

    def create_conversation(self, conversation_id: str) -> None:
        with self._ops() as conn:
            conn.execute(
                """
                insert into ops.conversations (id)
                values (%s)
                on conflict (id) do nothing
                """,
                (conversation_id,),
            )

    def close_conversation(self, conversation_id: str) -> None:
        with self._ops() as conn, conn.transaction():
            self._release_holds_in_transaction(
                conn,
                conversation_id=conversation_id,
                status="expired",
                reason="conversation_closed",
            )
            conn.execute(
                "update ops.conversations set ended_at = now() where id = %s",
                (conversation_id,),
            )
        self._invalidate_availability()

    def list_departments(self) -> list[dict[str, Any]]:
        key = ("departments",)
        cached = self._static_cache.get(key)
        if cached is not None:
            return cached
        with self._ops() as conn:
            rows = conn.execute(
                """
                select code, name, aliases, symptom_keywords, description,
                       location, phone, hours, emergency, age_min, age_max
                from ops.departments
                where active
                order by id
                """
            ).fetchall()
        result = [dict(row) for row in rows]
        self._static_cache.set(key, result)
        return result

    def department_exists(self, department_code: str) -> bool:
        """判断科室是否属于当前医院，防止模型编造科室代码。"""
        with self._ops() as conn:
            row = conn.execute(
                "select 1 from ops.departments where code = %s and active",
                (department_code,),
            ).fetchone()
        return row is not None

    def search_departments(
        self,
        *,
        symptoms: str,
        age_years: int | None = None,
        sex: str | None = None,
    ) -> list[dict[str, Any]]:
        del sex  # Sex is reserved for future department rules; no hard-coded restriction now.
        query = "".join(symptoms.lower().split())
        departments = self.list_departments()
        scored: list[tuple[float, dict[str, Any], list[str]]] = []
        for department in departments:
            age_min = department.get("age_min")
            age_max = department.get("age_max")
            if age_years is not None:
                if age_min is not None and age_years < age_min:
                    continue
                if age_max is not None and age_years > age_max:
                    continue

            reasons: list[str] = []
            score = 0.0
            if query:
                name = str(department["name"]).lower()
                aliases = [str(item).lower() for item in department["aliases"]]
                keywords = [str(item).lower() for item in department["symptom_keywords"]]
                if name in query or query in name:
                    score += 5
                    reasons.append(f"名称匹配：{department['name']}")
                for alias in aliases:
                    if alias and alias in query:
                        score += 4
                        reasons.append(f"别名匹配：{alias}")
                for keyword in keywords:
                    if keyword and keyword in query:
                        # 更长的症状关键词通常代表更具体的科室，优先于泛化科室。
                        score += 3 + min(len(keyword), 6) * 0.4
                        reasons.append(f"症状关键词：{keyword}")
                if department["description"] and query in str(department["description"]).lower():
                    score += 1
                    reasons.append("科室介绍匹配")
            if score:
                scored.append((score, department, reasons[:4]))

        if not scored:
            return [
                {
                    **department,
                    "score": 0,
                    "match_reasons": ["信息不足，需要进一步询问症状、年龄和持续时间"],
                }
                for department in departments[:3]
            ]

        scored.sort(key=lambda item: (-item[0], item[1]["name"]))
        return [
            {
                **department,
                "score": score,
                "match_reasons": reasons or ["科室候选"],
            }
            for score, department, reasons in scored[:5]
        ]

    def list_doctors(
        self,
        *,
        department_code: str,
        date_from: str | None = None,
        date_to: str | None = None,
        registration_type: str | None = None,
    ) -> list[dict[str, Any]]:
        now = datetime.now(_CLINIC_TIMEZONE)
        start = date.fromisoformat(date_from) if date_from else now.date()
        end = date.fromisoformat(date_to) if date_to else start + timedelta(days=13)
        cache_key = (
            "doctors",
            department_code,
            start.isoformat(),
            end.isoformat(),
            registration_type or "",
        )
        cached = self._availability_cache.get(cache_key)
        if cached is not None:
            return cached
        self._maybe_expire_stale_holds()
        params: list[Any] = [
            department_code,
            start,
            end,
            now.date(),
            now.date(),
            now.time().replace(tzinfo=None),
        ]
        type_filter = ""
        if registration_type:
            type_filter = "and s.registration_type = %s"
            params.append(registration_type)
        with self._ops() as conn:
            rows = conn.execute(
                f"""
                select d.code as doctor_code, d.name, d.title, d.specialties, d.profile,
                       dep.code as department_code, dep.name as department_name,
                       s.id as schedule_id, s.clinic_date, s.start_time, s.end_time,
                       s.registration_type, s.fee, s.remaining
                from ops.doctors d
                join ops.departments dep on dep.id = d.department_id
                join ops.clinic_schedules s on s.doctor_id = d.id
                where d.active and dep.active and s.active
                  and dep.code = %s
                  and s.clinic_date between %s and %s
                  and s.remaining > 0
                  and (
                      s.clinic_date > %s
                      or (s.clinic_date = %s and s.start_time > %s)
                  )
                  {type_filter}
                order by d.id, s.clinic_date, s.start_time
                """,
                tuple(params),
            ).fetchall()
        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            code = str(row["doctor_code"])
            doctor = grouped.setdefault(
                code,
                {
                    "doctor_code": code,
                    "name": row["name"],
                    "title": row["title"],
                    "department_code": row["department_code"],
                    "department_name": row["department_name"],
                    "specialties": row["specialties"],
                    "profile": row["profile"],
                    "slots": [],
                },
            )
            doctor["slots"].append(_slot_payload(row))
        doctors = list(grouped.values())[:5]
        for doctor in doctors:
            doctor["slots"] = doctor["slots"][:8]
        self._availability_cache.set(cache_key, doctors)
        return doctors

    def get_doctor(self, doctor_code: str) -> dict[str, Any] | None:
        key = ("doctor", doctor_code)
        cached = self._static_cache.get(key)
        if cached is not None:
            return cached
        with self._ops() as conn:
            row = conn.execute(
                """
                select d.code as doctor_code, d.name, d.title, d.specialties, d.profile,
                       d.languages, dep.code as department_code, dep.name as department_name,
                       dep.location, dep.phone
                from ops.doctors d
                join ops.departments dep on dep.id = d.department_id
                where d.code = %s and d.active
                """,
                (doctor_code,),
            ).fetchone()
        result = dict(row) if row else None
        if result is not None:
            self._static_cache.set(key, result)
        return result

    def list_slots(
        self,
        *,
        department_code: str | None = None,
        doctor_code: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> list[dict[str, Any]]:
        now = datetime.now(_CLINIC_TIMEZONE)
        start = date.fromisoformat(date_from) if date_from else now.date()
        end = date.fromisoformat(date_to) if date_to else start + timedelta(days=13)
        cache_key = (
            "slots",
            department_code or "",
            doctor_code or "",
            start.isoformat(),
            end.isoformat(),
        )
        cached = self._availability_cache.get(cache_key)
        if cached is not None:
            return cached
        self._maybe_expire_stale_holds()
        conditions = [
            "s.active",
            "s.remaining > 0",
            "s.clinic_date between %s and %s",
            "(s.clinic_date > %s or (s.clinic_date = %s and s.start_time > %s))",
        ]
        params: list[Any] = [
            start,
            end,
            now.date(),
            now.date(),
            now.time().replace(tzinfo=None),
        ]
        if department_code:
            conditions.append("dep.code = %s")
            params.append(department_code)
        if doctor_code:
            conditions.append("d.code = %s")
            params.append(doctor_code)
        with self._ops() as conn:
            rows = conn.execute(
                f"""
                select s.id as schedule_id, s.clinic_date, s.start_time, s.end_time,
                       s.registration_type, s.fee, s.remaining,
                       d.code as doctor_code, d.name as doctor_name, d.title,
                       dep.code as department_code, dep.name as department_name
                from ops.clinic_schedules s
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where {' and '.join(conditions)}
                order by s.clinic_date, s.start_time
                limit 50
                """,
                tuple(params),
            ).fetchall()
        result = [_slot_payload(row, include_doctor=True) for row in rows]
        self._availability_cache.set(cache_key, result)
        return result

    def prepare_booking(
        self,
        *,
        schedule_id: int,
        conversation_id: str,
        idempotency_key: str | None = None,
        patient_name: str,
        patient_phone: str,
        patient_age: int,
    ) -> dict[str, Any]:
        name = str(patient_name).strip()
        if not name:
            raise ValueError("请提供就诊人姓名")
        if len(name) > 30:
            raise ValueError("就诊人姓名过长")
        age = int(patient_age)
        if not 0 <= age <= 120:
            raise ValueError("就诊人年龄应在 0 到 120 岁之间")
        phone_encrypted = encrypt_phone(patient_phone, self._cipher)
        display_name = mask_name(name)
        self._expire_stale_holds()
        key = idempotency_key or f"{conversation_id}:{schedule_id}"
        token = secrets.token_urlsafe(18)
        token_hash = _hash_token(token)
        with (
            self._invalidate_availability_on_exit(),
            self._ops() as conn,
            conn.transaction(),
        ):
            self._ensure_conversation(conn, conversation_id)
            existing = conn.execute(
                """
                select *
                from ops.appointments
                where idempotency_key = %s and status in ('held', 'booked')
                for update
                """,
                (key,),
            ).fetchone()
            if existing:
                if existing["status"] == "held":
                    conn.execute(
                        """
                        update ops.appointments
                        set confirmation_token_hash = %s,
                            expires_at = now() + interval '10 minutes'
                        where id = %s
                        """,
                        (token_hash, existing["id"]),
                    )
                existing = conn.execute(
                    """
                    select a.*, s.clinic_date, s.start_time, s.end_time, s.registration_type,
                           s.fee, d.code as doctor_code, d.name as doctor_name, d.title,
                           dep.code as department_code, dep.name as department_name, dep.location
                    from ops.appointments a
                    join ops.clinic_schedules s on s.id = a.schedule_id
                    join ops.doctors d on d.id = s.doctor_id
                    join ops.departments dep on dep.id = s.department_id
                    where a.id = %s
                    """,
                    (existing["id"],),
                ).fetchone()
                return self._booking_payload(
                    existing,
                    token if existing["status"] == "held" else None,
                )

            self._release_holds_in_transaction(
                conn,
                conversation_id=conversation_id,
                status="expired",
                reason="superseded_by_new_selection",
            )
            schedule = conn.execute(
                """
                select s.*, d.code as doctor_code, d.name as doctor_name, d.title,
                       dep.code as department_code, dep.name as department_name,
                       dep.location
                from ops.clinic_schedules s
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where s.id = %s and s.active
                for update
                """,
                (schedule_id,),
            ).fetchone()
            if not schedule:
                raise ValueError("号源不存在")
            if schedule["remaining"] <= 0:
                raise ValueError("号源已满")

            conn.execute(
                """
                update ops.clinic_schedules
                set remaining = remaining - 1
                where id = %s and remaining > 0
                """,
                (schedule_id,),
            )
            appointment_id = uuid4()
            appointment_no = f"DEMO-{uuid4().hex[:8].upper()}"
            patient_ref = f"demo-{uuid4().hex[:8]}"
            expires_at = datetime.now(UTC) + timedelta(minutes=10)
            conn.execute(
                """
                insert into ops.appointments (
                    id, appointment_no, conversation_id, schedule_id, patient_ref,
                    patient_name, patient_phone_encrypted, patient_age,
                    patient_display_name,
                    status, idempotency_key, confirmation_token_hash, expires_at
                ) values (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    'held', %s, %s, %s
                )
                """,
                (
                    appointment_id,
                    appointment_no,
                    conversation_id,
                    schedule_id,
                    patient_ref,
                    name,
                    phone_encrypted,
                    age,
                    display_name,
                    key,
                    token_hash,
                    expires_at,
                ),
            )
            conn.execute(
                """
                insert into ops.appointment_events (appointment_id, event_type, detail)
                values (%s, 'held', %s)
                """,
                (appointment_id, json.dumps({"schedule_id": schedule_id})),
            )
            row = conn.execute(
                """
                select a.*, s.id as schedule_id, s.clinic_date, s.start_time, s.end_time,
                       s.registration_type,
                       s.fee, d.code as doctor_code, d.name as doctor_name, d.title,
                       dep.code as department_code, dep.name as department_name, dep.location
                from ops.appointments a
                join ops.clinic_schedules s on s.id = a.schedule_id
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where a.id = %s
                """,
                (appointment_id,),
            ).fetchone()
        return self._booking_payload(row, token)

    def confirm_booking(self, *, hold_id: str, confirmation_token: str) -> dict[str, Any]:
        failure: str | None = None
        result: dict[str, Any] | None = None
        with (
            self._invalidate_availability_on_exit(),
            self._ops() as conn,
            conn.transaction(),
        ):
            row = conn.execute(
                """
                select a.*, s.id as schedule_id, s.clinic_date, s.start_time, s.end_time,
                       s.registration_type,
                       s.fee, d.code as doctor_code, d.name as doctor_name, d.title,
                       dep.code as department_code, dep.name as department_name, dep.location
                from ops.appointments a
                join ops.clinic_schedules s on s.id = a.schedule_id
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where a.id = %s
                for update
                """,
                (hold_id,),
            ).fetchone()
            if not row:
                failure = "预约预占不存在"
            elif row["status"] != "held":
                failure = f"当前预约状态不能确认：{row['status']}"
            elif row["expires_at"] <= datetime.now(UTC):
                self._release_appointment_in_transaction(
                    conn,
                    appointment_id=row["id"],
                    schedule_id=row["schedule_id"],
                    status="expired",
                    reason="hold_expired",
                )
                failure = "预约预占已过期，请重新选择号源"
            elif not secrets.compare_digest(
                row["confirmation_token_hash"],
                _hash_token(confirmation_token),
            ):
                failure = "确认令牌不正确"
            else:
                conn.execute(
                    """
                    update ops.appointments
                    set status = 'booked', confirmed_at = now()
                    where id = %s
                    """,
                    (hold_id,),
                )
                conn.execute(
                    """
                    insert into ops.appointment_events (appointment_id, event_type)
                    values (%s, 'booked')
                    """,
                    (hold_id,),
                )
                row = conn.execute(
                    """
                    select a.*, s.clinic_date, s.start_time, s.end_time, s.registration_type,
                           s.fee, d.code as doctor_code, d.name as doctor_name, d.title,
                           dep.code as department_code, dep.name as department_name,
                           dep.location
                    from ops.appointments a
                    join ops.clinic_schedules s on s.id = a.schedule_id
                    join ops.doctors d on d.id = s.doctor_id
                    join ops.departments dep on dep.id = s.department_id
                    where a.id = %s
                    """,
                    (hold_id,),
                ).fetchone()
                result = self._booking_payload(row, None)
        if failure:
            raise ValueError(failure)
        return result or {}

    def get_appointment(self, appointment_no: str) -> dict[str, Any] | None:
        self._maybe_expire_stale_holds()
        with self._ops() as conn:
            row = conn.execute(
                """
                select a.*, s.clinic_date, s.start_time, s.end_time, s.registration_type,
                       s.fee, d.code as doctor_code, d.name as doctor_name, d.title,
                       dep.code as department_code, dep.name as department_name, dep.location
                from ops.appointments a
                join ops.clinic_schedules s on s.id = a.schedule_id
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where a.appointment_no = %s
                """,
                (appointment_no,),
            ).fetchone()
        return self._booking_payload(row, None) if row else None

    def list_active_appointments(self, conversation_id: str) -> list[dict[str, Any]]:
        self._maybe_expire_stale_holds()
        now = datetime.now(_CLINIC_TIMEZONE)
        with self._ops() as conn:
            rows = conn.execute(
                """
                select a.*, s.clinic_date, s.start_time, s.end_time, s.registration_type,
                       s.fee, d.code as doctor_code, d.name as doctor_name, d.title,
                       dep.code as department_code, dep.name as department_name, dep.location
                from ops.appointments a
                join ops.clinic_schedules s on s.id = a.schedule_id
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where a.conversation_id = %s
                  and a.status = 'booked'
                  and (
                      s.clinic_date > %s
                      or (s.clinic_date = %s and s.start_time > %s)
                  )
                order by s.clinic_date, s.start_time
                """,
                (
                    conversation_id,
                    now.date(),
                    now.date(),
                    now.time().replace(tzinfo=None),
                ),
            ).fetchall()
        return [self._booking_payload(row, None) for row in rows]

    def prepare_reschedule(
        self,
        *,
        appointment_no: str,
        schedule_id: int,
        conversation_id: str,
    ) -> dict[str, Any]:
        self._expire_stale_holds()
        key = f"reschedule:{conversation_id}:{appointment_no}:{schedule_id}"
        token = secrets.token_urlsafe(18)
        token_hash = _hash_token(token)
        with (
            self._invalidate_availability_on_exit(),
            self._ops() as conn,
            conn.transaction(),
        ):
            self._ensure_conversation(conn, conversation_id)
            existing = conn.execute(
                """
                select *
                from ops.appointments
                where idempotency_key = %s and status in ('held', 'booked')
                for update
                """,
                (key,),
            ).fetchone()
            if existing:
                if existing["status"] == "held":
                    conn.execute(
                        """
                        update ops.appointments
                        set confirmation_token_hash = %s,
                            expires_at = now() + interval '10 minutes'
                        where id = %s
                        """,
                        (token_hash, existing["id"]),
                    )
                payload = self._reschedule_result(conn, existing["id"])
                if existing["status"] == "held":
                    payload["confirmation_token"] = token
                    payload["next_step"] = (
                        "请把新号摘要和原预约一起复核给用户，明确说明确认后会取消原预约，"
                        "等待用户明确确认后再调用 confirm_reschedule"
                    )
                return payload

            old = conn.execute(
                """
                select a.*, s.id as schedule_id, s.clinic_date, s.start_time, s.end_time,
                       s.registration_type, s.fee, d.code as doctor_code,
                       d.name as doctor_name, d.title, dep.code as department_code,
                       dep.name as department_name, dep.location
                from ops.appointments a
                join ops.clinic_schedules s on s.id = a.schedule_id
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where a.appointment_no = %s and a.conversation_id = %s
                for update of a
                """,
                (appointment_no, conversation_id),
            ).fetchone()
            if not old:
                raise ValueError("预约不存在或不属于当前会话")
            if old["status"] != "booked":
                raise ValueError("当前预约状态不能改约")
            now = datetime.now(_CLINIC_TIMEZONE)
            old_start = datetime.combine(old["clinic_date"], old["start_time"], _CLINIC_TIMEZONE)
            if old_start <= now:
                raise ValueError("已经开始的预约不能改约")
            if int(old["schedule_id"]) == schedule_id:
                raise ValueError("新旧号源相同，不需要改约")

            self._release_holds_in_transaction(
                conn,
                conversation_id=conversation_id,
                status="expired",
                reason="superseded_by_new_reschedule",
            )
            schedule = conn.execute(
                """
                select s.*, d.code as doctor_code, d.name as doctor_name, d.title,
                       dep.code as department_code, dep.name as department_name,
                       dep.location
                from ops.clinic_schedules s
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where s.id = %s and s.active
                for update of s
                """,
                (schedule_id,),
            ).fetchone()
            if not schedule:
                raise ValueError("新号源不存在")
            if schedule["remaining"] <= 0:
                raise ValueError("新号源已满")

            conn.execute(
                """
                update ops.clinic_schedules
                set remaining = remaining - 1
                where id = %s and remaining > 0
                """,
                (schedule_id,),
            )
            appointment_id = uuid4()
            appointment_no_new = f"DEMO-{uuid4().hex[:8].upper()}"
            patient_ref = old["patient_ref"]
            expires_at = datetime.now(UTC) + timedelta(minutes=10)
            conn.execute(
                """
                insert into ops.appointments (
                    id, appointment_no, conversation_id, schedule_id, patient_ref,
                    patient_name, patient_phone_encrypted, patient_age,
                    patient_display_name,
                    status, idempotency_key, confirmation_token_hash, expires_at,
                    supersedes_appointment_id
                ) values (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    'held', %s, %s, %s, %s
                )
                """,
                (
                    appointment_id,
                    appointment_no_new,
                    conversation_id,
                    schedule_id,
                    patient_ref,
                    old["patient_name"],
                    old["patient_phone_encrypted"],
                    old["patient_age"],
                    old.get("patient_display_name") or "匿名用户",
                    key,
                    token_hash,
                    expires_at,
                    old["id"],
                ),
            )
            conn.execute(
                """
                insert into ops.appointment_events (appointment_id, event_type, detail)
                values (%s, 'held', %s)
                """,
                (
                    appointment_id,
                    json.dumps(
                        {
                            "schedule_id": schedule_id,
                            "reason": "reschedule",
                            "replaces_appointment_no": appointment_no,
                        }
                    ),
                ),
            )
            payload = self._reschedule_result(conn, appointment_id)
            payload["confirmation_token"] = token
            payload["next_step"] = (
                "请把新号摘要和原预约一起复核给用户，明确说明确认后会取消原预约，"
                "等待用户明确确认后再调用 confirm_reschedule"
            )
            return payload

    def confirm_reschedule(
        self,
        *,
        hold_id: str,
        confirmation_token: str,
    ) -> dict[str, Any]:
        failure: str | None = None
        result: dict[str, Any] | None = None
        with (
            self._invalidate_availability_on_exit(),
            self._ops() as conn,
            conn.transaction(),
        ):
            new_row = conn.execute(
                """
                select a.*, s.id as schedule_id, s.clinic_date, s.start_time, s.end_time,
                       s.registration_type, s.fee, d.code as doctor_code,
                       d.name as doctor_name, d.title, dep.code as department_code,
                       dep.name as department_name, dep.location
                from ops.appointments a
                join ops.clinic_schedules s on s.id = a.schedule_id
                join ops.doctors d on d.id = s.doctor_id
                join ops.departments dep on dep.id = s.department_id
                where a.id = %s
                for update of a
                """,
                (hold_id,),
            ).fetchone()
            if not new_row:
                failure = "改约预占不存在"
            elif new_row["status"] != "held":
                failure = f"当前改约状态不能确认：{new_row['status']}"
            elif new_row["expires_at"] <= datetime.now(UTC):
                self._release_appointment_in_transaction(
                    conn,
                    appointment_id=new_row["id"],
                    schedule_id=new_row["schedule_id"],
                    status="expired",
                    reason="reschedule_hold_expired",
                )
                failure = "改约预占已过期，原预约保持不变，请重新选择号源"
            elif not secrets.compare_digest(
                new_row["confirmation_token_hash"],
                _hash_token(confirmation_token),
            ):
                failure = "确认令牌不正确"
            elif not new_row.get("supersedes_appointment_id"):
                failure = "改约预占缺少原预约信息"
            else:
                old = conn.execute(
                    """
                    select *
                    from ops.appointments
                    where id = %s
                    for update
                    """,
                    (new_row["supersedes_appointment_id"],),
                ).fetchone()
                if not old:
                    self._release_appointment_in_transaction(
                        conn,
                        appointment_id=new_row["id"],
                        schedule_id=new_row["schedule_id"],
                        status="expired",
                        reason="reschedule_original_missing",
                    )
                    failure = "原预约不存在，已释放新号源"
                elif old["status"] != "booked":
                    self._release_appointment_in_transaction(
                        conn,
                        appointment_id=new_row["id"],
                        schedule_id=new_row["schedule_id"],
                        status="expired",
                        reason="reschedule_original_changed",
                    )
                    failure = "原预约状态已经变化，改约没有执行，请重新查询"
                else:
                    conn.execute(
                        """
                        update ops.appointments
                        set status = 'booked', confirmed_at = now()
                        where id = %s
                        """,
                        (new_row["id"],),
                    )
                    conn.execute(
                        """
                        insert into ops.appointment_events (appointment_id, event_type)
                        values (%s, 'booked')
                        """,
                        (new_row["id"],),
                    )
                    conn.execute(
                        """
                        update ops.clinic_schedules
                        set remaining = least(capacity, remaining + 1)
                        where id = %s
                        """,
                        (old["schedule_id"],),
                    )
                    conn.execute(
                        """
                        update ops.appointments
                        set status = 'cancelled',
                            cancelled_at = now(),
                            cancel_reason = 'rescheduled',
                            rescheduled_to_appointment_id = %s
                        where id = %s
                        """,
                        (new_row["id"], old["id"]),
                    )
                    conn.execute(
                        """
                        insert into ops.appointment_events (appointment_id, event_type, detail)
                        values (%s, 'rescheduled', %s)
                        """,
                        (
                            old["id"],
                            json.dumps(
                                {"replacement_appointment_no": new_row["appointment_no"]}
                            ),
                        ),
                    )
                    result = self._reschedule_result(conn, new_row["id"])

        if failure:
            raise ValueError(failure)
        return result or {}

    def _reschedule_result(self, conn: Any, replacement_id: Any) -> dict[str, Any]:
        row = conn.execute(
            """
            select a.*, s.clinic_date, s.start_time, s.end_time, s.registration_type,
                   s.fee, d.code as doctor_code, d.name as doctor_name, d.title,
                   dep.code as department_code, dep.name as department_name, dep.location,
                   old.appointment_no as replaces_appointment_no,
                   olds.clinic_date as replaces_clinic_date,
                   olds.start_time as replaces_start_time,
                   olds.end_time as replaces_end_time,
                   olds.registration_type as replaces_registration_type,
                   olds.fee as replaces_fee,
                   old.status as replaces_status,
                   olddo.name as replaces_doctor,
                   olddep.name as replaces_department,
                   olddep.location as replaces_location
            from ops.appointments a
            join ops.clinic_schedules s on s.id = a.schedule_id
            join ops.doctors d on d.id = s.doctor_id
            join ops.departments dep on dep.id = s.department_id
            join ops.appointments old on old.id = a.supersedes_appointment_id
            join ops.clinic_schedules olds on olds.id = old.schedule_id
            join ops.doctors olddo on olddo.id = olds.doctor_id
            join ops.departments olddep on olddep.id = olds.department_id
            where a.id = %s
            """,
            (replacement_id,),
        ).fetchone()
        payload = self._booking_payload(row, None)
        payload["replaces_appointment"] = {
            "appointment_no": row["replaces_appointment_no"],
            "status": "rescheduled"
            if row["replaces_status"] == "cancelled"
            else row["replaces_status"],
            "department": row["replaces_department"],
            "doctor": row["replaces_doctor"],
            "clinic_date": str(row["replaces_clinic_date"]),
            "start_time": str(row["replaces_start_time"]),
            "end_time": str(row["replaces_end_time"]),
            "registration_type": row["replaces_registration_type"],
            "fee": float(row["replaces_fee"]),
            "location": row["replaces_location"],
        }
        return payload

    @staticmethod
    def _release_appointment_in_transaction(
        conn: Any,
        *,
        appointment_id: Any,
        schedule_id: Any,
        status: str,
        reason: str,
    ) -> None:
        conn.execute(
            """
            update ops.clinic_schedules
            set remaining = least(capacity, remaining + 1)
            where id = %s
            """,
            (schedule_id,),
        )
        conn.execute(
            "update ops.appointments set status = %s where id = %s",
            (status, appointment_id),
        )
        conn.execute(
            """
            insert into ops.appointment_events (appointment_id, event_type, detail)
            values (%s, 'released', %s)
            """,
            (appointment_id, json.dumps({"reason": reason})),
        )

    def cancel_appointment(self, *, appointment_no: str, reason: str) -> dict[str, Any]:
        with (
            self._invalidate_availability_on_exit(),
            self._ops() as conn,
            conn.transaction(),
        ):
            row = conn.execute(
                """
                select a.*, s.id as schedule_id
                from ops.appointments a
                join ops.clinic_schedules s on s.id = a.schedule_id
                where a.appointment_no = %s
                for update
                """,
                (appointment_no,),
            ).fetchone()
            if not row:
                raise ValueError("预约不存在")
            if row["status"] == "cancelled":
                return {"appointment_no": appointment_no, "status": "cancelled", "released": False}
            if row["status"] not in {"held", "booked"}:
                raise ValueError(f"当前预约状态不能取消：{row['status']}")
            conn.execute(
                """
                update ops.clinic_schedules
                set remaining = least(capacity, remaining + 1)
                where id = %s
                """,
                (row["schedule_id"],),
            )
            conn.execute(
                """
                update ops.appointments
                set status = 'cancelled', cancelled_at = now(), cancel_reason = %s
                where id = %s
                """,
                (reason, row["id"]),
            )
            conn.execute(
                """
                insert into ops.appointment_events (appointment_id, event_type, detail)
                values (%s, 'cancelled', %s)
                """,
                (row["id"], json.dumps({"reason": reason})),
            )
        return {"appointment_no": appointment_no, "status": "cancelled", "released": True}

    def escalate_to_human(
        self,
        *,
        conversation_id: str,
        reason: str,
        urgency: str = "normal",
        contact: str | None = None,
    ) -> dict[str, Any]:
        with self._ops() as conn:
            self._ensure_conversation(conn, conversation_id)
            row = conn.execute(
                """
                insert into ops.handoffs (conversation_id, reason, urgency, contact)
                values (%s, %s, %s, %s)
                returning id, status, created_at
                """,
                (conversation_id, reason, urgency, contact),
            ).fetchone()
        return dict(row)

    def record_red_flag(self, *, conversation_id: str, text: str, rule_code: str) -> dict[str, Any]:
        with self._ops() as conn:
            self._ensure_conversation(conn, conversation_id)
            conn.execute(
                "update ops.conversations set risk_level = 'emergency' where id = %s",
                (conversation_id,),
            )
        return self.escalate_to_human(
            conversation_id=conversation_id,
            reason=f"红旗症状 {rule_code}: {text[:500]}",
            urgency="emergency",
        )

    def log_tool_call(
        self,
        *,
        conversation_id: str,
        tool_name: str,
        arguments: str,
        result: str,
        status: str,
        latency_ms: int,
    ) -> None:
        try:
            args = json.loads(arguments) if arguments else {}
            result_payload = json.loads(result) if result else {}
        except json.JSONDecodeError:
            args, result_payload = {"raw": arguments}, {"raw": result}
        with self._ops() as conn:
            conn.execute(
                """
                insert into ops.tool_calls (
                    conversation_id, tool_name, arguments, result, status, latency_ms
                ) values (%s, %s, %s, %s, %s, %s)
                """,
                (
                    conversation_id,
                    tool_name,
                    json.dumps(args, ensure_ascii=False),
                    json.dumps(result_payload, ensure_ascii=False),
                    status,
                    latency_ms,
                ),
            )

    def search_knowledge(
        self,
        *,
        query: str,
        category: str | None = None,
        department_code: str | None = None,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        normalized_query = " ".join(query.lower().split())
        limit = max(1, min(top_k, 10))
        cache_key = (
            "knowledge",
            normalized_query,
            category or "",
            department_code or "",
            limit,
        )
        cached = self._knowledge_cache.get(cache_key)
        if cached is not None:
            return cached
        vector = vector_literal(self._embedder.embed_one(query))
        conditions = [
            "d.status = 'active'",
            "(d.effective_to is null or d.effective_to >= current_date)",
        ]
        params: list[Any] = [vector, query]
        if category:
            conditions.append("d.category = %s")
            params.append(category)
        if department_code:
            conditions.append("(d.department_code = %s or d.department_code is null)")
            params.append(department_code)
        params.append(limit)
        with self._kb() as conn:
            rows = conn.execute(
                f"""
                with scored as (
                    select c.id, c.content, d.title, d.category, d.department_code,
                           d.source, d.version,
                           1 - (c.embedding <=> %s::vector) as vector_score,
                           similarity(c.content, %s) as text_score
                    from kb.chunks c
                    join kb.documents d on d.id = c.document_id
                    where {' and '.join(conditions)}
                )
                select *, (0.78 * vector_score + 0.22 * text_score) as score
                from scored
                order by score desc
                limit %s
                """,
                tuple(params),
            ).fetchall()
        result = [
            {
                "title": row["title"],
                "category": row["category"],
                "department_code": row["department_code"],
                "source": row["source"],
                "version": row["version"],
                "content": row["content"],
                "score": round(float(row["score"]), 4),
            }
            for row in rows
        ]
        self._knowledge_cache.set(cache_key, result)
        return result

    def _booking_payload(self, row: dict[str, Any] | None, token: str | None) -> dict[str, Any]:
        if row is None:
            return {}
        status = row["status"]
        if status == "cancelled" and row.get("cancel_reason") == "rescheduled":
            status = "rescheduled"
        internal = {
            "hold_id": str(row["id"]),
            "appointment_no": row["appointment_no"],
            "status": status,
            "patient_name": row.get("patient_display_name")
            or mask_name(row.get("patient_name") or "匿名用户"),
            "patient_phone": (
                mask_phone(
                    decrypt_phone(row["patient_phone_encrypted"], self._cipher)
                )
                if row.get("patient_phone_encrypted")
                else None
            ),
            "patient_age": row.get("patient_age"),
            "department": row.get("department_name"),
            "department_code": row.get("department_code"),
            "doctor": row.get("doctor_name"),
            "doctor_code": row.get("doctor_code"),
            "title": row.get("title"),
            "clinic_date": str(row.get("clinic_date")),
            "start_time": str(row.get("start_time")),
            "end_time": str(row.get("end_time")),
            "registration_type": row.get("registration_type"),
            "fee": float(row["fee"]) if row.get("fee") is not None else None,
            "location": row.get("location"),
            "expires_at": row.get("expires_at").isoformat() if row.get("expires_at") else None,
            "demo": True,
        }
        if token:
            internal["confirmation_token"] = token
            internal["next_step"] = (
                "请把摘要读给用户，并等待用户明确确认后再调用 confirm_booking"
            )
        return internal

    def _maybe_expire_stale_holds(self) -> int:
        now = monotonic()
        if now - self._last_expiry_check < 5.0:
            return 0
        self._last_expiry_check = now
        return self._expire_stale_holds()

    def _expire_stale_holds(self) -> int:
        with self._ops() as conn:
            rows = conn.execute(
                """
                with expired as (
                    update ops.appointments a
                    set status = 'expired'
                    where a.id in (
                        select id
                        from ops.appointments
                        where status = 'held' and expires_at <= now()
                        for update skip locked
                    )
                    returning a.id, a.schedule_id
                ),
                restored as (
                    update ops.clinic_schedules s
                    set remaining = least(s.capacity, s.remaining + 1)
                    from expired e
                    where s.id = e.schedule_id
                    returning s.id
                )
                insert into ops.appointment_events (appointment_id, event_type, detail)
                select e.id, 'released', jsonb_build_object('reason', 'hold_expired')
                from expired e
                returning appointment_id
                """
            ).fetchall()
        if rows:
            self._invalidate_availability()
        return len(rows)

    @staticmethod
    def _release_holds_in_transaction(
        conn: Any,
        *,
        conversation_id: str,
        status: str,
        reason: str,
    ) -> None:
        rows = conn.execute(
            """
            select id, schedule_id
            from ops.appointments
            where conversation_id = %s and status = 'held'
            for update
            """,
            (conversation_id,),
        ).fetchall()
        for row in rows:
            conn.execute(
                """
                update ops.clinic_schedules
                set remaining = least(capacity, remaining + 1)
                where id = %s
                """,
                (row["schedule_id"],),
            )
            conn.execute(
                "update ops.appointments set status = %s where id = %s",
                (status, row["id"]),
            )
            conn.execute(
                """
                insert into ops.appointment_events (appointment_id, event_type, detail)
                values (%s, 'released', %s)
                """,
                (row["id"], json.dumps({"reason": reason})),
            )

    @staticmethod
    def _ensure_conversation(conn: Any, conversation_id: str) -> None:
        conn.execute(
            """
            insert into ops.conversations (id)
            values (%s)
            on conflict (id) do nothing
            """,
            (conversation_id,),
        )


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _slot_payload(row: dict[str, Any], *, include_doctor: bool = False) -> dict[str, Any]:
    payload = {
        "schedule_id": row["schedule_id"],
        "clinic_date": str(row["clinic_date"]),
        "start_time": str(row["start_time"]),
        "end_time": str(row["end_time"]),
        "registration_type": row["registration_type"],
        "fee": float(row["fee"]),
        "remaining": row["remaining"],
    }
    if include_doctor:
        payload.update(
            {
                "doctor_code": row["doctor_code"],
                "doctor_name": row["doctor_name"],
                "title": row["title"],
                "department_code": row["department_code"],
                "department_name": row["department_name"],
            }
        )
    return payload


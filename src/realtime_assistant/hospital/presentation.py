from __future__ import annotations

from collections import defaultdict
from datetime import date, time
from typing import Any

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def format_date(value: str | date) -> str:
    parsed = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{parsed.month}月{parsed.day}日（{_WEEKDAYS[parsed.weekday()]}）"


def format_clock(value: str | time) -> str:
    parsed = time.fromisoformat(value) if isinstance(value, str) else value
    hour = parsed.hour
    minute = parsed.minute
    if minute == 0:
        return f"{hour}点"
    if minute == 30:
        return f"{hour}点半"
    return f"{hour}点{minute:02d}分"


def summarize_doctors(
    doctors: list[dict[str, Any]],
    *,
    registration_type: str | None = None,
) -> str:
    """Build a short spoken summary without implying continuous coverage."""
    if not doctors:
        return "这段时间暂未查到可预约号源。"

    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for doctor in doctors:
        for slot in doctor.get("slots", []):
            item = {**slot, "_doctor": doctor}
            if registration_type and item.get("registration_type") != registration_type:
                continue
            by_date[str(item["clinic_date"])].append(item)

    date_parts: list[str] = []
    for clinic_date in sorted(by_date)[:2]:
        slots = by_date[clinic_date]
        grouped: dict[tuple[str, str, float], list[dict[str, Any]]] = defaultdict(list)
        for slot in slots:
            doctor = slot["_doctor"]
            key = (
                str(doctor["doctor_code"]),
                str(slot["registration_type"]),
                float(slot["fee"]),
            )
            grouped[key].append(slot)

        groups: list[tuple[dict[str, Any], str, float, str]] = []
        for (_, slot_type, fee), items in grouped.items():
            doctor = items[0]["_doctor"]
            groups.append((doctor, slot_type, fee, _slot_time_phrase(items)))
        groups.sort(key=lambda item: (item[0]["name"], item[1], item[2]))

        doctor_count = len({item[0]["doctor_code"] for item in groups})
        prefix = f"{format_date(clinic_date)}"
        if doctor_count == 1:
            doctor, slot_type, fee, time_phrase = groups[0]
            date_parts.append(
                f"{prefix}，{doctor['name']}医生有{slot_type}，"
                f"{time_phrase}，挂号费{fee:g}元"
            )
            continue

        names = "、".join(dict.fromkeys(str(item[0]["name"]) for item in groups))
        details = "；".join(
            f"{doctor['name']}医生{slot_type}，{time_phrase}，挂号费{fee:g}元"
            for doctor, slot_type, fee, time_phrase in groups[:3]
        )
        date_parts.append(f"{prefix}有{names}等{doctor_count}位医生出诊，{details}")

    if len(by_date) > 2:
        date_parts.append("后面也还有可预约日期")
    return "。".join(date_parts) + "。"


def summarize_slots(
    slots: list[dict[str, Any]],
    *,
    registration_type: str | None = None,
) -> str:
    by_doctor: dict[str, dict[str, Any]] = {}
    for slot in slots:
        code = str(slot["doctor_code"])
        doctor = by_doctor.setdefault(
            code,
            {
                "doctor_code": code,
                "name": slot["doctor_name"],
                "title": slot.get("title"),
                "slots": [],
            },
        )
        doctor["slots"].append(slot)
    return summarize_doctors(
        list(by_doctor.values()),
        registration_type=registration_type,
    )


def _slot_time_phrase(slots: list[dict[str, Any]]) -> str:
    ordered = sorted(slots, key=lambda item: str(item["start_time"]))
    runs: list[list[dict[str, Any]]] = []
    for slot in ordered:
        if not runs:
            runs.append([slot])
            continue
        previous = runs[-1][-1]
        if str(previous["end_time"]) == str(slot["start_time"]):
            runs[-1].append(slot)
        else:
            runs.append([slot])

    parts = [
        f"{format_clock(run[0]['start_time'])}到{format_clock(run[-1]['end_time'])}"
        if len(run) > 1
        else format_clock(run[0]["start_time"])
        for run in runs
    ]
    if len(parts) == 1:
        suffix = "连续有号" if len(runs[0]) > 1 else "有号"
        return f"{parts[0]}{suffix}"
    if len(parts) == 2:
        return "和".join(parts) + "有号"
    return "、".join(parts[:3]) + "等时间有号"


def public_booking_payload(payload: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "appointment_no",
        "status",
        "patient_name",
        "patient_phone",
        "patient_age",
        "department",
        "doctor",
        "title",
        "clinic_date",
        "start_time",
        "end_time",
        "registration_type",
        "fee",
        "location",
        "expires_at",
    )
    return {key: payload[key] for key in allowed if key in payload}

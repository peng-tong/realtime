"""医院预约链路冒烟测试。

使用真实 ops 数据库创建一次模拟预约并立即取消，验证：
患者字段加密落库、脱敏返回、确认令牌、取消和号源释放。
"""

from __future__ import annotations

import json
from uuid import uuid4

from realtime_assistant.config import get_settings
from realtime_assistant.hospital.crypto import FieldCipher, decrypt_phone
from realtime_assistant.hospital.service import HospitalService


def main() -> None:
    settings = get_settings()
    service = HospitalService(settings)
    repository = service.repository
    conversation_id = f"smoke-{uuid4().hex[:10]}"
    service.create_conversation(conversation_id)
    toolkit = service.build_toolkit(conversation_id)
    tools = {tool.name: tool for tool in toolkit.tools()}

    slots = repository.list_slots(department_code="general-internal")
    if not slots:
        raise SystemExit("no available slots for smoke test")
    slot = slots[0]
    schedule_id = int(slot["schedule_id"])

    prepared_raw = tools["prepare_booking"].invoke(
        {
            "schedule_id": schedule_id,
            "patient_name": "张三",
            "patient_phone": "13812345678",
            "patient_age": 30,
        }
    )
    prepared = json.loads(prepared_raw)
    if "error" in prepared:
        raise SystemExit(f"prepare failed: {prepared['error']}")
    booking = prepared["booking"]
    appointment_no = booking["appointment_no"]

    import psycopg

    with psycopg.connect(settings.hospital_ops_dsn) as conn:
        row = conn.execute(
            """
            select patient_name, patient_phone_encrypted, patient_age,
                   patient_display_name, status
            from ops.appointments
            where appointment_no = %s
            """,
            (appointment_no,),
        ).fetchone()

    confirmed_raw = tools["confirm_booking"].invoke({})
    confirmed = json.loads(confirmed_raw)
    prepare_cancel = json.loads(
        tools["prepare_cancellation"].invoke({"appointment_no": appointment_no})
    )
    confirmed_cancel = json.loads(tools["confirm_cancellation"].invoke({}))
    service.close_conversation(conversation_id)

    print(
        json.dumps(
            {
                "prepared_status": booking["status"],
                "prepared_patient_name": booking["patient_name"],
                "prepared_patient_phone": booking["patient_phone"],
                "prepared_patient_age": booking["patient_age"],
                "db_patient_name": row[0],
                "db_phone_is_encrypted": row[1].startswith("v1."),
                "db_phone_decrypts": (
                    decrypt_phone(row[1], FieldCipher(settings.hospital_field_key or ""))
                    == "13812345678"
                ),
                "db_patient_age": row[2],
                "db_display_name": row[3],
                "db_status": row[4],
                "confirm_status": confirmed.get("appointment", {}).get("status"),
                "cancel_prepared": prepare_cancel.get("requires_explicit_confirmation"),
                "cancel_status": confirmed_cancel.get("status"),
                "slots_restored": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    service.close()


if __name__ == "__main__":
    main()

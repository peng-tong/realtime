import json
from pathlib import Path

import pytest

from realtime_assistant.hospital.crypto import generate_field_key
from realtime_assistant.hospital.presentation import summarize_doctors, summarize_slots
from realtime_assistant.hospital.prompts import build_hospital_instructions
from realtime_assistant.hospital.red_flags import detect_red_flag
from realtime_assistant.hospital.seed import chunk_text
from realtime_assistant.hospital.tools import HospitalToolkit
from realtime_assistant.tools import redact_tool_result


def test_red_flag_detection() -> None:
    chest = detect_red_flag("我胸口痛，还出了很多汗")
    assert chest is not None
    assert chest["code"] == "chest_pain"

    child = detect_red_flag("孩子抽搐了")
    assert child is not None
    assert child["code"] == "child_emergency"


def test_normal_symptom_is_not_red_flag() -> None:
    assert detect_red_flag("我最近有点咳嗽") is None
    assert detect_red_flag("孩子发烧两天了") is None


def test_negated_red_flag_does_not_trigger() -> None:
    assert detect_red_flag("没有胸痛，也没有呼吸困难") is None
    assert detect_red_flag("孩子发烧，但是没有抽搐") is None
    assert detect_red_flag("我没有胸痛，但是喘不上气") is not None


def test_more_natural_red_flag_phrases_are_covered() -> None:
    assert detect_red_flag("孩子刚才烧抽了")["code"] == "child_emergency"
    assert detect_red_flag("老人突然半边身子麻")["code"] == "stroke"
    assert detect_red_flag("吃错药了")["code"] == "poisoning"
    assert detect_red_flag("腹泻还肚子剧痛")["code"] == "digestive_emergency"
    assert detect_red_flag("腹泻伴便血")["code"] == "digestive_emergency"


def test_chunk_text_keeps_context() -> None:
    text = "\n".join(["第一段症状说明", "第二段就诊流程", "第三段预约规则"])
    chunks = chunk_text(text, size=20, overlap=4)
    assert chunks
    assert "第一段" in chunks[0]
    assert any("预约规则" in chunk for chunk in chunks)


def test_hospital_prompt_routes_service_intent_before_medical_questions() -> None:
    prompt = build_hospital_instructions("测试医院")

    assert "医院客服专员" in prompt
    assert "首要任务：先受理诉求" in prompt
    assert "不预设用户是来看病的" in prompt
    assert "不要默认先问“哪里不舒服”" in prompt
    assert "就医场景只做科室路由" in prompt
    assert "政策和医保问题：基于受控知识" in prompt
    assert "就医问题有没有变成诊断或健康建议" in prompt
    assert "不要用一句笼统的“建议及时就医”结束" in prompt
    assert "禁止根据单一症状推测病因" in prompt
    assert "禁止给家庭护理、饮食、补液" in prompt
    assert "科室名称必须原样来自 search_departments" in prompt
    assert "错误：“可能是吃坏东西" in prompt
    assert "不逐条复述 JSON" in prompt
    assert "不要把离散时段说成连续覆盖" in prompt
    assert "价格和号源类型不同要明确比较" in prompt
    assert "schedule_id" in prompt
    assert "confirmation_token" in prompt
    assert "单独的“嗯”" in prompt
    assert "release_booking_hold" in prompt
    assert "prepare_cancellation" in prompt
    assert "绝不能假装已经留号" in prompt
    assert "prepare_reschedule" in prompt
    assert "no_reschedulable_appointment" in prompt
    assert "additional_booking=true" in prompt
    assert len(prompt) < 8000


def test_availability_summary_merges_price_without_faking_continuity() -> None:
    doctors = [
        {
            "doctor_code": "doc-ped-01",
            "name": "刘子涵",
            "slots": [
                {
                    "clinic_date": "2026-12-21",
                    "start_time": "09:00:00",
                    "end_time": "09:20:00",
                    "registration_type": "专家号",
                    "fee": 50,
                },
                {
                    "clinic_date": "2026-12-21",
                    "start_time": "10:30:00",
                    "end_time": "10:50:00",
                    "registration_type": "专家号",
                    "fee": 50,
                },
            ],
        }
    ]
    summary = summarize_doctors(doctors)

    assert "9点和10点半有号" in summary
    assert "挂号费50元" in summary
    assert summary.count("50元") == 1
    assert "9点到10点50" not in summary


def test_contiguous_slots_can_be_summarized_as_a_range() -> None:
    doctors = [
        {
            "doctor_code": "doc-test",
            "name": "测试医生",
            "slots": [
                {
                    "clinic_date": "2026-12-21",
                    "start_time": "09:00:00",
                    "end_time": "09:20:00",
                    "registration_type": "普通号",
                    "fee": 20,
                },
                {
                    "clinic_date": "2026-12-21",
                    "start_time": "09:20:00",
                    "end_time": "09:40:00",
                    "registration_type": "普通号",
                    "fee": 20,
                },
            ],
        }
    ]
    assert "9点到9点40分连续有号" in summarize_doctors(doctors)


def test_flat_slots_use_the_same_spoken_summary() -> None:
    summary = summarize_slots(
        [
            {
                "doctor_code": "doc-ped-01",
                "doctor_name": "刘子涵",
                "clinic_date": "2026-12-21",
                "start_time": "14:00:00",
                "end_time": "14:20:00",
                "registration_type": "专家号",
                "fee": 50,
            }
        ]
    )
    assert "刘子涵医生" in summary
    assert "14点有号" in summary


def test_slot_tools_use_string_department_and_registration_codes() -> None:
    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=None,  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }
    schema = tools["list_doctors"].args_schema.model_json_schema()

    department = schema["properties"]["department_code"]
    assert department["type"] == "string"
    assert "enum" not in department

    registration = schema["properties"]["registration_type"]
    registration_values = registration.get("enum") or next(
        item["enum"] for item in registration["anyOf"] if "enum" in item
    )
    assert registration_values == ["普通号", "专家号"]


def test_department_tool_rejects_unknown_department_code() -> None:
    class FakeRepository:
        def department_exists(self, department_code: str) -> bool:
            return department_code == "gastroenterology"

    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=FakeRepository(),  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }

    rejected = json.loads(
        tools["list_doctors"].invoke({"department_code": "cardiology"})
    )
    assert rejected["error"].startswith("医院没有科室")
    assert "不要编造科室" in rejected["next_step"]


def test_department_seed_data_covers_symptom_routing() -> None:
    departments = json.loads(
        Path(__file__).resolve().parents[1].joinpath(
            "data", "hospital", "departments.json"
        ).read_text(encoding="utf-8")
    )
    by_code = {item["code"]: item for item in departments}

    assert len(departments) >= 20
    assert "消化内科" == by_code["gastroenterology"]["name"]
    assert "腹泻" in by_code["gastroenterology"]["symptom_keywords"]
    assert "腹泻" not in by_code["general-internal"]["symptom_keywords"]
    assert "咳嗽" in by_code["respiratory"]["symptom_keywords"]
    assert "心悸" in by_code["cardiology"]["symptom_keywords"]
    assert "头晕" in by_code["neurology"]["symptom_keywords"]
    assert "血糖" in by_code["endocrinology"]["symptom_keywords"]
    assert "腰痛" in by_code["orthopedics"]["symptom_keywords"]
    assert "尿频" in by_code["urology"]["symptom_keywords"]
    assert "焦虑" in by_code["psychology"]["symptom_keywords"]


def test_department_tool_only_allows_current_hospital_departments() -> None:
    class FakeRepository:
        def search_departments(self, **_: object) -> list[dict[str, object]]:
            return [
                {
                    "code": "general-internal",
                    "name": "内科",
                    "score": 3,
                    "match_reasons": ["症状关键词：腹泻"],
                }
            ]

    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=FakeRepository(),  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }
    payload = json.loads(
        tools["search_departments"].invoke(
            {
                "symptoms": "成人腹泻",
                "age_years": 30,
            }
        )
    )

    assert payload["departments"][0]["name"] == "内科"
    assert "不得补充消化内科" in payload["reply_rule"]
    assert "继续询问是否需要查询最近的号源" in payload["reply_rule"]


def test_booking_token_stays_in_server_side_toolkit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOSPITAL_FIELD_KEY", generate_field_key())

    class FakeRepository:
        def __init__(self) -> None:
            self.confirmed: dict[str, str] | None = None
            self.received: dict[str, object] = {}

        def list_active_appointments(self, conversation_id: str) -> list[dict[str, object]]:
            del conversation_id
            return []

        def prepare_booking(self, **payload: object) -> dict[str, object]:
            self.received = payload
            return {
                "hold_id": "server-only-hold",
                "confirmation_token": "server-only-token",
                "appointment_no": "DEMO-ABC12345",
                "status": "held",
                "patient_name": "张*",
                "patient_phone": "138****5678",
                "patient_age": 30,
                "department": "儿科",
                "doctor": "刘子涵",
                "clinic_date": "2026-12-21",
                "start_time": "09:00:00",
                "end_time": "09:20:00",
                "registration_type": "专家号",
                "fee": 50,
                "location": "门诊楼1层C区",
            }

        def confirm_booking(self, **payload: str) -> dict[str, object]:
            self.confirmed = payload
            return {
                "appointment_no": "DEMO-ABC12345",
                "status": "booked",
                "department": "儿科",
                "doctor": "刘子涵",
                "clinic_date": "2026-12-21",
                "start_time": "09:00:00",
                "end_time": "09:20:00",
                "registration_type": "专家号",
                "fee": 50,
                "location": "门诊楼1层C区",
            }

    repository = FakeRepository()
    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=repository,  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }

    prepared = json.loads(
        tools["prepare_booking"].invoke(
            {
                "schedule_id": 7,
                "patient_name": "张三",
                "patient_phone": "13812345678",
                "patient_age": 30,
            }
        )
    )
    serialized = json.dumps(prepared, ensure_ascii=False)
    assert "server-only-hold" not in serialized
    assert "server-only-token" not in serialized
    assert prepared["hold_minutes"] == 10
    assert prepared["booking"]["patient_phone"] == "138****5678"
    assert prepared["booking"]["patient_name"] == "张*"
    assert "13812345678" not in serialized
    assert repository.received["patient_phone"] == "13812345678"

    tools["confirm_booking"].invoke({})
    assert repository.confirmed == {
        "hold_id": "server-only-hold",
        "confirmation_token": "server-only-token",
    }


def test_tool_result_redacts_internal_identifiers_for_client() -> None:
    redacted = redact_tool_result(
        json.dumps(
            {
                "slots": [
                    {
                        "schedule_id": 7,
                        "doctor_code": "doc-ped-01",
                        "remaining": 3,
                        "start_time": "09:00:00",
                    }
                ]
            }
        )
    )
    payload = json.loads(redacted)
    assert "schedule_id" not in payload["slots"][0]
    assert "doctor_code" not in payload["slots"][0]
    assert "remaining" not in payload["slots"][0]
    assert payload["slots"][0]["start_time"] == "09:00:00"


def test_cancellation_requires_two_server_side_steps() -> None:
    class FakeRepository:
        def __init__(self) -> None:
            self.cancelled: dict[str, str] | None = None

        def list_active_appointments(self, conversation_id: str) -> list[dict[str, object]]:
            del conversation_id
            return [_appointment("DEMO-ABC12345", status="booked", doctor="赵文博")]

        def get_appointment(self, appointment_no: str) -> dict[str, object]:
            return {
                "appointment_no": appointment_no,
                "status": "booked",
                "department": "儿科",
                "doctor": "赵文博",
                "clinic_date": "2026-12-21",
                "start_time": "09:00:00",
                "end_time": "09:20:00",
                "registration_type": "普通号",
                "fee": 20,
                "location": "门诊楼1层C区",
            }

        def cancel_appointment(self, **payload: str) -> dict[str, object]:
            self.cancelled = payload
            return {
                "appointment_no": payload["appointment_no"],
                "status": "cancelled",
                "released": True,
            }

    repository = FakeRepository()
    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=repository,  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }

    prepared = json.loads(tools["prepare_cancellation"].invoke({}))
    assert prepared["requires_explicit_confirmation"] is True
    assert repository.cancelled is None
    assert "cancel_appointment" not in tools

    confirmed = json.loads(tools["confirm_cancellation"].invoke({}))
    assert confirmed["released"] is True
    assert repository.cancelled == {
        "appointment_no": "DEMO-ABC12345",
        "reason": "用户明确确认取消",
    }


def _appointment(
    appointment_no: str,
    *,
    status: str,
    clinic_date: str = "2026-12-29",
    doctor: str = "张明远",
) -> dict[str, object]:
    return {
        "appointment_no": appointment_no,
        "status": status,
        "department": "内科",
        "doctor": doctor,
        "clinic_date": clinic_date,
        "start_time": "09:00:00",
        "end_time": "09:20:00",
        "registration_type": "专家号",
        "fee": 50,
        "location": "门诊楼2层A区",
    }


def test_reschedule_without_active_appointment_does_not_create_booking() -> None:
    class FakeRepository:
        def __init__(self) -> None:
            self.prepare_reschedule_calls = 0

        def list_active_appointments(self, conversation_id: str) -> list[dict[str, object]]:
            del conversation_id
            return []

        def prepare_reschedule(self, **_: object) -> dict[str, object]:
            self.prepare_reschedule_calls += 1
            return {}

    repository = FakeRepository()
    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=repository,  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }
    result = json.loads(tools["prepare_reschedule"].invoke({"new_schedule_id": 88}))

    assert result["error"] == "no_reschedulable_appointment"
    assert repository.prepare_reschedule_calls == 0
    assert "不要创建预约" in result["next_step"]


def test_multiple_active_appointments_require_explicit_target() -> None:
    class FakeRepository:
        def list_active_appointments(self, conversation_id: str) -> list[dict[str, object]]:
            del conversation_id
            return [
                _appointment("DEMO-ONE", status="booked"),
                _appointment("DEMO-TWO", status="booked", doctor="李静"),
            ]

    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=FakeRepository(),  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }
    result = json.loads(tools["prepare_reschedule"].invoke({"new_schedule_id": 88}))

    assert result["error"] == "ambiguous_reschedule_target"
    assert {item["appointment_no"] for item in result["candidates"]} == {
        "DEMO-ONE",
        "DEMO-TWO",
    }


def test_reschedule_prepare_and_confirm_are_two_phase() -> None:
    class FakeRepository:
        def __init__(self) -> None:
            self.prepared: dict[str, object] | None = None
            self.confirmed: dict[str, str] | None = None

        def list_active_appointments(self, conversation_id: str) -> list[dict[str, object]]:
            del conversation_id
            return [_appointment("DEMO-OLD", status="booked")]

        def prepare_reschedule(self, **payload: object) -> dict[str, object]:
            self.prepared = payload
            return {
                "hold_id": "reschedule-hold",
                "confirmation_token": "reschedule-token",
                "appointment_no": "DEMO-NEW",
                "status": "held",
                "department": "内科",
                "doctor": "张明远",
                "clinic_date": "2026-12-31",
                "start_time": "14:00:00",
                "end_time": "14:20:00",
                "registration_type": "专家号",
                "fee": 50,
                "location": "门诊楼2层A区",
                "replaces_appointment": _appointment("DEMO-OLD", status="booked"),
            }

        def confirm_reschedule(self, **payload: str) -> dict[str, object]:
            self.confirmed = payload
            return {
                "appointment_no": "DEMO-NEW",
                "status": "booked",
                "department": "内科",
                "doctor": "张明远",
                "clinic_date": "2026-12-31",
                "start_time": "14:00:00",
                "end_time": "14:20:00",
                "registration_type": "专家号",
                "fee": 50,
                "location": "门诊楼2层A区",
                "replaces_appointment": _appointment("DEMO-OLD", status="rescheduled"),
            }

    repository = FakeRepository()
    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=repository,  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }
    prepared = json.loads(tools["prepare_reschedule"].invoke({"new_schedule_id": 88}))
    serialized = json.dumps(prepared, ensure_ascii=False)

    assert repository.prepared == {
        "appointment_no": "DEMO-OLD",
        "schedule_id": 88,
        "conversation_id": "test",
    }
    assert repository.confirmed is None
    assert prepared["original_appointment"]["appointment_no"] == "DEMO-OLD"
    assert "reschedule-token" not in serialized
    assert "reschedule-hold" not in serialized

    confirmed = json.loads(tools["confirm_reschedule"].invoke({}))
    assert repository.confirmed == {
        "hold_id": "reschedule-hold",
        "confirmation_token": "reschedule-token",
    }
    assert confirmed["original_appointment"]["status"] == "rescheduled"


def test_existing_booking_blocks_accidental_second_booking() -> None:
    class FakeRepository:
        def __init__(self) -> None:
            self.created = 0

        def list_active_appointments(self, conversation_id: str) -> list[dict[str, object]]:
            del conversation_id
            return [_appointment("DEMO-OLD", status="booked")]

        def prepare_booking(self, **_: object) -> dict[str, object]:
            self.created += 1
            return {
                "hold_id": "new-hold",
                "confirmation_token": "new-token",
                "appointment_no": "DEMO-NEW",
                "status": "held",
                "department": "内科",
                "doctor": "张明远",
                "clinic_date": "2026-12-31",
                "start_time": "14:00:00",
                "end_time": "14:20:00",
                "registration_type": "专家号",
                "fee": 50,
                "location": "门诊楼2层A区",
            }

    repository = FakeRepository()
    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=repository,  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }

    patient = {
        "schedule_id": 88,
        "patient_name": "张三",
        "patient_phone": "13812345678",
        "patient_age": 30,
    }
    blocked = json.loads(tools["prepare_booking"].invoke(patient))
    assert "已经有有效预约" in blocked["error"]
    assert repository.created == 0

    allowed = json.loads(
        tools["prepare_booking"].invoke(
            {**patient, "additional_booking": True}
        )
    )
    assert allowed["requires_explicit_confirmation"] is True
    assert repository.created == 1


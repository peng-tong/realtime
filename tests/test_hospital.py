import json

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


def test_slot_tools_use_exact_department_and_registration_codes() -> None:
    tools = {
        tool.name: tool
        for tool in HospitalToolkit(
            repository=None,  # type: ignore[arg-type]
            conversation_id="test",
        ).tools()
    }
    schema = tools["list_doctors"].args_schema.model_json_schema()

    department = schema["properties"]["department_code"]
    assert "pediatrics" in department["enum"]
    assert "PED" not in department["enum"]

    registration = schema["properties"]["registration_type"]
    registration_values = registration.get("enum") or next(
        item["enum"] for item in registration["anyOf"] if "enum" in item
    )
    assert registration_values == ["普通号", "专家号"]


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


def test_booking_token_stays_in_server_side_toolkit() -> None:
    class FakeRepository:
        def __init__(self) -> None:
            self.confirmed: dict[str, str] | None = None

        def prepare_booking(self, **_: object) -> dict[str, object]:
            return {
                "hold_id": "server-only-hold",
                "confirmation_token": "server-only-token",
                "appointment_no": "DEMO-ABC12345",
                "status": "held",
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

    prepared = json.loads(tools["prepare_booking"].invoke({"schedule_id": 7}))
    serialized = json.dumps(prepared, ensure_ascii=False)
    assert "server-only-hold" not in serialized
    assert "server-only-token" not in serialized
    assert prepared["hold_minutes"] == 10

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

    prepared = json.loads(
        tools["prepare_cancellation"].invoke({"appointment_no": "DEMO-ABC12345"})
    )
    assert prepared["requires_explicit_confirmation"] is True
    assert repository.cancelled is None
    assert "cancel_appointment" not in tools

    confirmed = json.loads(tools["confirm_cancellation"].invoke({}))
    assert confirmed["released"] is True
    assert repository.cancelled == {
        "appointment_no": "DEMO-ABC12345",
        "reason": "用户明确确认取消",
    }


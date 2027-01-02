from __future__ import annotations

import json
from typing import Any, Literal

from langchain_core.tools import BaseTool, StructuredTool

from realtime_assistant.hospital.presentation import (
    public_booking_payload,
    summarize_doctors,
    summarize_slots,
)
from realtime_assistant.hospital.repository import HospitalRepository
from realtime_assistant.tools import get_current_time

RegistrationType = Literal["普通号", "专家号"]


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _public_reschedule_result(result: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "new_appointment": public_booking_payload(result),
    }
    replaced = result.get("replaces_appointment")
    if isinstance(replaced, dict):
        payload["original_appointment"] = public_booking_payload(replaced)
    return payload


class HospitalToolkit:
    def __init__(self, repository: HospitalRepository, conversation_id: str) -> None:
        self._repository = repository
        self._conversation_id = conversation_id
        self._pending_hold: dict[str, str] | None = None
        self._pending_reschedule: dict[str, str] | None = None
        self._pending_cancellation: dict[str, str] | None = None

    def tools(self) -> tuple[BaseTool, ...]:
        return (
            self._search_departments_tool(),
            self._search_knowledge_tool(),
            self._list_doctors_tool(),
            self._list_slots_tool(),
            self._get_doctor_tool(),
            self._get_preparation_tool(),
            self._get_visit_guide_tool(),
            self._prepare_booking_tool(),
            self._confirm_booking_tool(),
            self._release_booking_hold_tool(),
            self._list_active_appointments_tool(),
            self._prepare_reschedule_tool(),
            self._confirm_reschedule_tool(),
            self._release_reschedule_hold_tool(),
            self._get_appointment_tool(),
            self._prepare_cancellation_tool(),
            self._confirm_cancellation_tool(),
            self._escalate_tool(),
            self._red_flag_tool(),
            get_current_time,
        )

    def _search_departments_tool(self) -> BaseTool:
        def search_departments(
            symptoms: str,
            age_years: int | None = None,
            sex: str | None = None,
        ) -> str:
            result = self._repository.search_departments(
                symptoms=symptoms,
                age_years=age_years,
                sex=sex,
            )
            return _dump(
                {
                    "departments": result,
                    "reply_rule": (
                        "只能从 departments 中选择当前医院真实存在的科室，"
                        "科室名称必须原样使用；不得补充消化内科等未返回科室。"
                        "缺少年龄或大人/孩子信息且候选包含儿科和成人科室时，"
                        "先用一句话补问，不要猜年龄。"
                        "推荐科室后继续询问是否需要查询最近的号源。"
                    ),
                }
            )

        return StructuredTool.from_function(
            func=search_departments,
            name="search_departments",
            description=(
                "根据用户症状、年龄和性别查询候选就诊科室。"
                "只用于医院客服的科室路由，不用于诊断或健康建议。"
                "调用前尽量确认患者年龄或大人/孩子、持续时间和危险信号。"
                "返回科室名称、位置、年龄限制和匹配原因；回复时只能使用返回值中的科室。"
            ),
        )

    def _search_knowledge_tool(self) -> BaseTool:
        def search_knowledge(
            query: str,
            category: str | None = None,
            department_code: str | None = None,
            top_k: int = 5,
        ) -> str:
            result = self._repository.search_knowledge(
                query=query,
                category=category,
                department_code=department_code,
                top_k=top_k,
            )
            return _dump({"results": result})

        return StructuredTool.from_function(
            func=search_knowledge,
            name="search_knowledge",
            description=(
                "检索医院模拟知识库，回答挂号、取消、医保、停车、报告、"
                "就诊准备和科室说明等问题。回答政策问题前优先使用。"
            ),
        )

    def _list_doctors_tool(self) -> BaseTool:
        def list_doctors(
            department_code: str,
            date_from: str | None = None,
            date_to: str | None = None,
            registration_type: RegistrationType | None = None,
        ) -> str:
            if not self._repository.department_exists(department_code):
                return _dump(
                    {
                        "error": f"医院没有科室：{department_code}",
                        "next_step": (
                            "不要编造科室。请先用 search_departments 重新确认"
                            "当前医院真实存在的科室。"
                        ),
                    }
                )
            result = self._repository.list_doctors(
                department_code=department_code,
                date_from=date_from,
                date_to=date_to,
                registration_type=registration_type,
            )
            return _dump(
                {
                    "spoken_summary": summarize_doctors(
                        result,
                        registration_type=registration_type,
                    ),
                    "doctors": result,
                    "reply_rule": (
                        "优先把 spoken_summary 改成符合当前语境的短口语；"
                        "不要逐条朗读 slots，不要朗读任何内部编号。"
                    ),
                }
            )

        return StructuredTool.from_function(
            func=list_doctors,
            name="list_doctors",
            description=(
                "按科室和日期查询有剩余号源的医生及可预约时段。"
                "department_code 必须原样使用 search_departments 返回的 code；"
                "registration_type 只能是普通号或专家号。"
                "spoken_summary 已经按日期、医生、号源类型和价格归并，"
                "回答时优先使用它；doctors 仅供选择具体 schedule_id。"
                "不要逐条朗读 slots、schedule_id 或其他内部编号。"
            ),
        )

    def _list_slots_tool(self) -> BaseTool:
        def list_slots(
            department_code: str | None = None,
            doctor_code: str | None = None,
            date_from: str | None = None,
            date_to: str | None = None,
        ) -> str:
            if department_code and not self._repository.department_exists(department_code):
                return _dump(
                    {
                        "error": f"医院没有科室：{department_code}",
                        "next_step": "请先用 search_departments 确认当前医院真实存在的科室。",
                    }
                )
            result = self._repository.list_slots(
                department_code=department_code,
                doctor_code=doctor_code,
                date_from=date_from,
                date_to=date_to,
            )
            return _dump(
                {
                    "spoken_summary": summarize_slots(result),
                    "slots": result,
                    "reply_rule": (
                        "优先把 spoken_summary 改成符合当前语境的短口语；"
                        "不要逐条朗读 slots，不要朗读任何内部编号。"
                    ),
                }
            )

        return StructuredTool.from_function(
            func=list_slots,
            name="list_slots",
            description=(
                "查询指定科室或医生的可预约号源。spoken_summary 已按医生、日期、"
                "号源类型和价格归并。回答时优先使用它，不要朗读内部编号或排班明细。"
            ),
        )

    def _get_doctor_tool(self) -> BaseTool:
        def get_doctor_profile(doctor_code: str) -> str:
            return _dump(self._repository.get_doctor(doctor_code) or {"error": "医生不存在"})

        return StructuredTool.from_function(
            func=get_doctor_profile,
            name="get_doctor_profile",
            description="查询医生的职称、专长、科室和出诊地点。",
        )

    def _get_preparation_tool(self) -> BaseTool:
        def get_preparation(department_code: str | None = None) -> str:
            result = self._repository.search_knowledge(
                query="就诊准备 空腹 检查 儿童 孕期 携带资料",
                category="preparation",
                department_code=department_code,
                top_k=3,
            )
            return _dump({"results": result})

        return StructuredTool.from_function(
            func=get_preparation,
            name="get_preparation",
            description="查询就诊前的空腹、资料、儿童和孕期准备事项。",
        )

    def _get_visit_guide_tool(self) -> BaseTool:
        def get_visit_guide(topic: str) -> str:
            result = self._repository.search_knowledge(
                query=topic,
                category="visit_guide",
                top_k=3,
            )
            return _dump({"results": result})

        return StructuredTool.from_function(
            func=get_visit_guide,
            name="get_visit_guide",
            description="查询地址、停车、医保、发票、报告领取等就诊指南。",
        )

    def _prepare_booking_tool(self) -> BaseTool:
        def prepare_booking(
            schedule_id: int,
            patient_name: str,
            patient_phone: str,
            patient_age: int,
            additional_booking: bool = False,
            idempotency_key: str | None = None,
        ) -> str:
            active = self._repository.list_active_appointments(self._conversation_id)
            if active and not additional_booking:
                public_active = [public_booking_payload(item) for item in active]
                return _dump(
                    {
                        "error": "当前会话已经有有效预约",
                        "active_appointments": public_active,
                        "next_step": (
                            "先判断用户是要改约还是再加一个预约。"
                            "改到别的日期必须使用 prepare_reschedule；"
                            "只有用户明确说再约一个或给家人另约时，"
                            "才能把 additional_booking 设为 true 后重试。"
                        ),
                    }
                )
            try:
                result = self._repository.prepare_booking(
                    schedule_id=schedule_id,
                    conversation_id=self._conversation_id,
                    idempotency_key=idempotency_key,
                    patient_name=patient_name,
                    patient_phone=patient_phone,
                    patient_age=patient_age,
                )
            except ValueError as exc:
                return _dump({"error": str(exc)})
            self._pending_reschedule = None
            if result.get("status") == "held":
                self._pending_hold = {
                    "hold_id": str(result["hold_id"]),
                    "confirmation_token": str(result["confirmation_token"]),
                    "appointment_no": str(result["appointment_no"]),
                }
            else:
                self._pending_hold = None
            return _dump(
                {
                    "booking": public_booking_payload(result),
                    "hold_minutes": 10,
                    "requires_explicit_confirmation": result.get("status") == "held",
                    "next_step": (
                        "用口语复核就诊人脱敏姓名、手机号后四位、年龄、科室、医生、"
                        "日期、时间、号源类型、挂号费和十分钟保留时间，"
                        "然后等待用户明确确认。"
                    ),
                }
            )

        return StructuredTool.from_function(
            func=prepare_booking,
            name="prepare_booking",
            description=(
                "预占一个模拟号源并返回可口述的待确认摘要。内部预占信息留在服务端。"
                "调用前必须已收集就诊人姓名、手机号和年龄。"
                "用户选定具体医生和时间且信息齐全后应立即调用；成功前不能声称已经留号。"
                "如果当前会话已有有效预约，默认会拒绝，防止把改约误做成第二个预约。"
                "改时间应使用 prepare_reschedule；只有用户明确要求再约一个或给他人另约时，"
                "才设置 additional_booking=true。"
                "调用成功后复核脱敏姓名、手机号后四位、年龄、科室、医生、日期、时间、"
                "挂号费和十分钟保留时间，"
                "等待用户明确确认后才能调用 confirm_booking。"
            ),
        )

    def _confirm_booking_tool(self) -> BaseTool:
        def confirm_booking() -> str:
            if self._pending_hold is None:
                if self._pending_reschedule is not None:
                    return _dump(
                        {
                            "error": "当前待确认的是改约，不是新预约",
                            "next_step": "按改约摘要向用户确认，确认后调用 confirm_reschedule。",
                        }
                    )
                return _dump(
                    {
                        "error": "当前没有待确认的预占",
                        "next_step": "先请用户选定具体号源，再调用 prepare_booking。",
                    }
                )
            try:
                result = self._repository.confirm_booking(
                    hold_id=self._pending_hold["hold_id"],
                    confirmation_token=self._pending_hold["confirmation_token"],
                )
            except ValueError as exc:
                if "过期" in str(exc):
                    self._pending_hold = None
                return _dump(
                    {
                        "error": str(exc),
                        "next_step": "用自然语言说明原因，并主动帮用户重新选号。",
                    }
                )
            self._pending_hold = None
            return _dump(
                {
                    "appointment": public_booking_payload(result),
                    "demo": True,
                }
            )

        return StructuredTool.from_function(
            func=confirm_booking,
            name="confirm_booking",
            description=(
                "用户明确确认预约后，完成最近一次 prepare_booking 创建的模拟预约。"
                "本工具不需要参数，内部令牌由服务端保管。"
            ),
        )

    def _release_booking_hold_tool(self) -> BaseTool:
        def release_booking_hold() -> str:
            if self._pending_hold is None:
                if self._pending_reschedule is not None:
                    return _dump(
                        {
                            "released": False,
                            "message": "当前待释放的是改约预占",
                            "next_step": "调用 release_reschedule_hold，原预约会保持不变。",
                        }
                    )
                return _dump({"released": False, "message": "当前没有待确认的预占"})
            appointment_no = self._pending_hold["appointment_no"]
            try:
                result = self._repository.cancel_appointment(
                    appointment_no=appointment_no,
                    reason="用户放弃当前预占",
                )
            except ValueError as exc:
                return _dump({"error": str(exc)})
            self._pending_hold = None
            return _dump(
                {
                    "released": bool(result.get("released")),
                    "appointment_no": appointment_no,
                }
            )

        return StructuredTool.from_function(
            func=release_booking_hold,
            name="release_booking_hold",
            description=(
                "用户明确表示暂不预约、放弃当前号源或重新选择时，释放最近一次待确认预占。"
                "本工具不需要参数。"
            ),
        )

    def _list_active_appointments_tool(self) -> BaseTool:
        def list_active_appointments() -> str:
            appointments = self._repository.list_active_appointments(self._conversation_id)
            public = [public_booking_payload(item) for item in appointments]
            return _dump(
                {
                    "active_appointments": public,
                    "count": len(public),
                    "next_step": (
                        "没有预约时可用于确认当前会话状态；存在多个预约时，"
                        "必须让用户说明要改哪一个。"
                    ),
                }
            )

        return StructuredTool.from_function(
            func=list_active_appointments,
            name="list_active_appointments",
            description=(
                "查询当前会话里尚未开始的已确认预约。用于判断用户说换时间时，"
                "是改已有预约、更改待确认选择，还是仅重新查询号源。"
            ),
        )

    def _prepare_reschedule_tool(self) -> BaseTool:
        def prepare_reschedule(
            new_schedule_id: int,
            appointment_no: str | None = None,
        ) -> str:
            if appointment_no is None:
                active = self._repository.list_active_appointments(self._conversation_id)
                if not active:
                    return _dump(
                        {
                            "error": "no_reschedulable_appointment",
                            "message": "当前会话没有可改约的有效预约",
                            "suggested_action": "ask_whether_to_query_or_create_new_booking",
                            "next_step": (
                                "不要创建预约。先问用户是想查询新时间的号源，"
                                "还是想新约一个号；用户明确要新约后再用 prepare_booking。"
                            ),
                        }
                    )
                if len(active) > 1:
                    candidates = [public_booking_payload(item) for item in active]
                    return _dump(
                        {
                            "error": "ambiguous_reschedule_target",
                            "candidates": candidates,
                            "next_step": (
                                "当前有多个有效预约，请复述候选并让用户明确选择要改哪一个。"
                            ),
                        }
                    )
                appointment_no = str(active[0]["appointment_no"])

            try:
                result = self._repository.prepare_reschedule(
                    appointment_no=appointment_no,
                    schedule_id=new_schedule_id,
                    conversation_id=self._conversation_id,
                )
            except ValueError as exc:
                return _dump({"error": str(exc)})

            if result.get("status") == "held":
                self._pending_reschedule = {
                    "hold_id": str(result["hold_id"]),
                    "confirmation_token": str(result["confirmation_token"]),
                    "appointment_no": str(result["appointment_no"]),
                    "original_appointment_no": str(
                        result["replaces_appointment"]["appointment_no"]
                    ),
                }
            else:
                self._pending_reschedule = None
            self._pending_hold = None
            self._pending_cancellation = None
            payload = _public_reschedule_result(result)
            payload.update(
                {
                    "hold_minutes": 10,
                    "requires_explicit_confirmation": result.get("status") == "held",
                    "next_step": (
                        "同时复述原预约和新号源，明确说明确认后会取消原预约；"
                        "用户明确确认后才能调用 confirm_reschedule。"
                    ),
                }
            )
            return _dump(payload)

        return StructuredTool.from_function(
            func=prepare_reschedule,
            name="prepare_reschedule",
            description=(
                "用户已有已确认预约，并想把时间或医生换到新号源时，先预占新号源。"
                "本工具不会取消原预约，只准备替换；原预约在确认前保持不变。"
                "不传 appointment_no 时，如果当前会话只有一个有效预约会自动选中；"
                "没有有效预约会返回 no_reschedulable_appointment，绝不能自动新约。"
            ),
        )

    def _confirm_reschedule_tool(self) -> BaseTool:
        def confirm_reschedule() -> str:
            if self._pending_reschedule is None:
                if self._pending_hold is not None:
                    return _dump(
                        {
                            "error": "当前待确认的是新预约，不是改约",
                            "next_step": "按新预约摘要向用户确认，确认后调用 confirm_booking。",
                        }
                    )
                return _dump(
                    {
                        "error": "当前没有待确认的改约",
                        "next_step": "先用 prepare_reschedule 查询并预占新号源。",
                    }
                )
            try:
                result = self._repository.confirm_reschedule(
                    hold_id=self._pending_reschedule["hold_id"],
                    confirmation_token=self._pending_reschedule["confirmation_token"],
                )
            except ValueError as exc:
                self._pending_reschedule = None
                return _dump(
                    {
                        "error": str(exc),
                        "next_step": "说明原预约当前是否保留，并主动提供重新选号。",
                    }
                )
            self._pending_reschedule = None
            payload = _public_reschedule_result(result)
            payload["demo"] = True
            return _dump(payload)

        return StructuredTool.from_function(
            func=confirm_reschedule,
            name="confirm_reschedule",
            description=(
                "用户明确确认改约后，原子完成新预约并取消原预约。"
                "本工具不需要参数，不能在新号源未准备时调用。"
            ),
        )

    def _release_reschedule_hold_tool(self) -> BaseTool:
        def release_reschedule_hold() -> str:
            if self._pending_reschedule is None:
                return _dump({"released": False, "message": "当前没有待确认的改约预占"})
            replacement_no = self._pending_reschedule["appointment_no"]
            try:
                result = self._repository.cancel_appointment(
                    appointment_no=replacement_no,
                    reason="用户放弃改约，保留原预约",
                )
            except ValueError as exc:
                return _dump({"error": str(exc)})
            self._pending_reschedule = None
            return _dump(
                {
                    "released": bool(result.get("released")),
                    "replacement_appointment_no": replacement_no,
                    "original_unchanged": True,
                }
            )

        return StructuredTool.from_function(
            func=release_reschedule_hold,
            name="release_reschedule_hold",
            description=(
                "用户放弃改约或重新选时间时，只释放待确认的新号源，"
                "原预约保持不变。本工具不需要参数。"
            ),
        )

    def _get_appointment_tool(self) -> BaseTool:
        def get_appointment(appointment_no: str) -> str:
            result = self._repository.get_appointment(appointment_no)
            return _dump(
                {"appointment": public_booking_payload(result)}
                if result
                else {"error": "预约不存在"}
            )

        return StructuredTool.from_function(
            func=get_appointment,
            name="get_appointment",
            description="按 DEMO 预约号查询模拟预约详情。",
        )

    def _prepare_cancellation_tool(self) -> BaseTool:
        def prepare_cancellation(appointment_no: str | None = None) -> str:
            if appointment_no is None:
                active = self._repository.list_active_appointments(self._conversation_id)
                if not active:
                    return _dump(
                        {
                            "error": "no_cancellable_appointment",
                            "message": "当前会话没有可取消的有效预约",
                        }
                    )
                if len(active) > 1:
                    return _dump(
                        {
                            "error": "ambiguous_cancellation_target",
                            "candidates": [
                                public_booking_payload(item) for item in active
                            ],
                            "next_step": "请复述多个有效预约，让用户明确选择要取消哪一个。",
                        }
                    )
                appointment_no = str(active[0]["appointment_no"])
            appointment = self._repository.get_appointment(appointment_no)
            if not appointment:
                return _dump({"error": "预约不存在"})
            public = public_booking_payload(appointment)
            if public.get("status") == "cancelled":
                return _dump(
                    {
                        "appointment": public,
                        "already_cancelled": True,
                        "next_step": "告诉用户这个预约之前已经取消了，不要重复操作。",
                    }
                )
            if public.get("status") == "expired":
                return _dump(
                    {
                        "appointment": public,
                        "already_expired": True,
                        "next_step": "说明这个预占已经失效，不需要再次取消。",
                    }
                )
            if public.get("status") == "rescheduled":
                return _dump(
                    {
                        "appointment": public,
                        "already_rescheduled": True,
                        "next_step": "说明这个预约已经改到其他时间，不需要再次取消。",
                    }
                )
            if public.get("status") == "held":
                return _dump(
                    {
                        "appointment": public,
                        "next_step": (
                            "这是尚未确认的预占，不要走取消预约流程；"
                            "请确认用户是否要放弃当前预占。"
                        ),
                    }
                )
            if self._pending_reschedule is not None:
                replacement_no = self._pending_reschedule["appointment_no"]
                try:
                    self._repository.cancel_appointment(
                        appointment_no=replacement_no,
                        reason="用户转为取消原预约，释放改约预占",
                    )
                except ValueError:
                    pass
                self._pending_reschedule = None
            self._pending_cancellation = {"appointment_no": appointment_no}
            return _dump(
                {
                    "appointment": public,
                    "requires_explicit_confirmation": True,
                    "next_step": (
                        "用口语复述医生、日期和时间，明确询问用户是否确定取消；"
                        "得到清楚确认后才能调用 confirm_cancellation。"
                    ),
                }
            )

        return StructuredTool.from_function(
            func=prepare_cancellation,
            name="prepare_cancellation",
            description=(
                "用户提出取消预约后，先查询并准备取消摘要，不会真正取消。"
                "当前会话只有一个有效预约时可省略 appointment_no 自动定位；"
                "有多个有效预约时必须让用户选择。"
                "调用后必须复述医生和就诊时间，等待用户明确确认。"
            ),
        )

    def _confirm_cancellation_tool(self) -> BaseTool:
        def confirm_cancellation(reason: str = "用户明确确认取消") -> str:
            if self._pending_cancellation is None:
                return _dump(
                    {
                        "error": "当前没有待确认的取消请求",
                        "next_step": "先用 prepare_cancellation 查询并复述预约。",
                    }
                )
            try:
                result = self._repository.cancel_appointment(
                    appointment_no=self._pending_cancellation["appointment_no"],
                    reason=reason,
                )
            except ValueError as exc:
                return _dump({"error": str(exc)})
            self._pending_cancellation = None
            return _dump(result)

        return StructuredTool.from_function(
            func=confirm_cancellation,
            name="confirm_cancellation",
            description=(
                "用户明确确认取消后，执行最近一次 prepare_cancellation 准备的取消。"
                "不要在没有准备取消的情况下调用。"
            ),
        )

    def _escalate_tool(self) -> BaseTool:
        def escalate_to_human(
            reason: str,
            urgency: str = "normal",
            contact: str | None = None,
        ) -> str:
            result = self._repository.escalate_to_human(
                conversation_id=self._conversation_id,
                reason=reason,
                urgency=urgency,
                contact=contact,
            )
            return _dump({"handoff": result, "note": "已创建模拟人工转接工单"})

        return StructuredTool.from_function(
            func=escalate_to_human,
            name="escalate_to_human",
            description="创建模拟人工转接工单。低置信度、投诉、复杂问题或用户要求人工时使用。",
        )

    def _red_flag_tool(self) -> BaseTool:
        def record_red_flag(description: str, rule_code: str = "manual") -> str:
            result = self._repository.record_red_flag(
                conversation_id=self._conversation_id,
                text=description,
                rule_code=rule_code,
            )
            return _dump(
                {
                    "handoff": result,
                    "instruction": "请立即建议用户拨打 120 或前往急诊，不要继续普通挂号。",
                }
            )

        return StructuredTool.from_function(
            func=record_red_flag,
            name="record_red_flag",
            description="记录紧急风险并创建高优先级模拟转接工单。",
        )


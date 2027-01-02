"""FastAPI 应用工厂、REST 端点和 WebSocket 入口。

应用通过显式依赖注入创建会话桥接，测试可替换配置、会话存储、工具和 Provider
工厂，而无需访问真实 DashScope 服务。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket
from fastapi.middleware.cors import CORSMiddleware

from realtime_assistant.config import Settings, get_settings
from realtime_assistant.hospital.service import HospitalService
from realtime_assistant.memory import SessionStore, session_store
from realtime_assistant.protocol import StartOptions
from realtime_assistant.server.bridge import ProviderFactory, SessionBridge
from realtime_assistant.tools import DEFAULT_TOOLS, tool_names

logger = logging.getLogger(__name__)


def create_app(
    *,
    settings: Settings | None = None,
    sessions: SessionStore | None = None,
    tools: tuple[Any, ...] | list[Any] | None = None,
    hospital_service: HospitalService | None = None,
    provider_factory: ProviderFactory | None = None,
) -> FastAPI:
    """创建 FastAPI 应用。

    参数均为可选覆盖项；生产入口使用默认配置和默认 DashScope Provider，
    测试通常传入隔离的 ``SessionStore`` 与 ``FakeProvider`` 工厂。
    """
    resolved_settings = settings or get_settings()
    resolved_sessions = sessions or session_store
    resolved_tools = tuple(DEFAULT_TOOLS if tools is None else tools)
    resolved_hospital = hospital_service
    if resolved_hospital is None and resolved_settings.hospital_ready:
        resolved_hospital = HospitalService(resolved_settings)

    app = FastAPI(
        title="Realtime Voice Assistant",
        version="0.2.0",
        description=(
            "Realtime and text-only general LLM backend with a unified "
            "WebSocket conversation protocol."
        ),
    )
    # Web 前端与后端不同端口时需要 CORS；白名单来自服务端配置。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 把依赖放到 app.state，便于测试和后续扩展读取同一个应用实例。
    app.state.settings = resolved_settings
    app.state.sessions = resolved_sessions
    app.state.tools = resolved_tools
    app.state.hospital_service = resolved_hospital
    app.state.provider_factory = provider_factory

    @app.get("/")
    async def root() -> dict[str, Any]:
        """返回服务发现信息和主要端点地址。"""
        return {
            "name": "realtime-voice-assistant",
            "version": "0.2.0",
            "docs": "/docs",
            "config": "/api/config",
            "health": "/api/health",
            "websocket": "/ws/conversation",
        }

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        """返回进程存活状态与上游配置状态。

        缺少 API Key 时仍返回 HTTP 200，但 ``status`` 为 ``degraded``，便于
        启动脚本区分“服务未启动”和“服务已启动但未配置”。
        """
        return {
            "status": "ok" if resolved_settings.is_configured else "degraded",
            "configured": resolved_settings.is_configured,
            "engine": resolved_settings.conversation_engine,
            "hospital_configured": resolved_hospital is not None,
            "model": resolved_settings.active_model,
            "provider": "dashscope",
        }

    @app.get("/api/config")
    async def config() -> dict[str, Any]:
        """返回可安全公开的模型、音色、音频和工具能力。"""
        names = tool_names(resolved_tools) if resolved_settings.realtime_enable_tools else []
        hospital_names: list[str] = []
        if resolved_hospital is not None:
            hospital_names = tool_names(
                list(resolved_hospital.build_toolkit("config-preview").tools())
            )
        return resolved_settings.public_config(
            tools=names,
            hospital_tools=hospital_names,
        )

    def require_hospital() -> HospitalService:
        if resolved_hospital is None:
            raise HTTPException(
                status_code=503,
                detail="医院数据库未配置，请设置 HOSPITAL_OPS_DSN 和 HOSPITAL_KB_DSN",
            )
        return resolved_hospital

    @app.get("/api/hospital/config")
    async def hospital_config() -> dict[str, Any]:
        service = require_hospital()
        return {
            "name": resolved_settings.hospital_name,
            "demo": True,
            "notice": "虚构医院演示数据，不提供真实医疗服务。",
            "engine": resolved_settings.conversation_engine,
            "tools": tool_names(list(service.build_toolkit("config-preview").tools())),
        }

    @app.get("/api/hospital/departments")
    async def hospital_departments() -> dict[str, Any]:
        service = require_hospital()
        departments = await asyncio.to_thread(service.repository.list_departments)
        return {"departments": departments}

    @app.get("/api/hospital/doctors")
    async def hospital_doctors(department_code: str) -> dict[str, Any]:
        service = require_hospital()
        doctors = await asyncio.to_thread(
            service.repository.list_doctors,
            department_code=department_code,
        )
        return {"doctors": doctors}

    @app.get("/api/hospital/appointments/{appointment_no}")
    async def hospital_appointment(appointment_no: str) -> dict[str, Any]:
        service = require_hospital()
        appointment = await asyncio.to_thread(
            service.repository.get_appointment,
            appointment_no,
        )
        return appointment or {"error": "预约不存在"}

    @app.get("/api/protocol")
    async def protocol() -> dict[str, Any]:
        """以机器可读形式描述当前 WebSocket 协议。"""
        return {
            "audio_enabled": resolved_settings.active_audio_enabled,
            "engine": resolved_settings.conversation_engine,
            "text_only": resolved_settings.conversation_engine == "general",
            "start_schema": StartOptions.model_json_schema(),
            "client_messages": [
                {"type": "start", "description": "必须是连接后的第一条文本消息"},
                {
                    "type": "binary",
                    "description": "仅语音模式：16kHz/16bit/单声道 PCM，建议每 100ms 一包",
                },
                {"type": "commit", "description": "仅语音模式：手动提交音频并触发推理"},
                {"type": "cancel", "description": "取消当前模型回复并清空播放"},
                {"type": "text", "description": "发送文字消息，字段 text"},
                {"type": "ping", "description": "应用层心跳"},
            ],
            "server_messages": [
                {"type": "ready"},
                {"type": "state"},
                {"type": "transcript"},
                {"type": "speech_started"},
                {"type": "playback_clear"},
                {"type": "response_done"},
                {"type": "tool"},
                {"type": "error"},
                {
                    "type": "binary",
                    "description": "仅语音模式：24kHz/16bit/单声道 PCM 音频",
                },
            ],
        }

    @app.get("/api/sessions/{session_id}/messages")
    async def session_messages(session_id: str) -> dict[str, Any]:
        """读取内存中的转写历史；未知会话返回空列表而不是 404。"""
        memory = resolved_sessions.get(session_id)
        if memory is None:
            return {"session_id": session_id, "messages": []}
        return {"session_id": session_id, "messages": memory.snapshot()}

    @app.websocket("/ws/conversation")
    async def websocket_conversation(websocket: WebSocket) -> None:
        """为每个连接创建独立桥接实例，连接结束后释放其 Provider。"""
        bridge = SessionBridge(
            websocket=websocket,
            settings=resolved_settings,
            sessions=resolved_sessions,
            tools=resolved_tools,
            hospital_service=resolved_hospital,
            provider_factory=provider_factory,
        )
        await bridge.run()

    return app


app = create_app()


def main() -> None:
    """``realtime-server`` 命令行入口：启动单个 Uvicorn 进程。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    uvicorn.run(
        "realtime_assistant.server.app:app",
        host=settings.server_host,
        port=settings.server_port,
        reload=False,
    )


if __name__ == "__main__":
    main()


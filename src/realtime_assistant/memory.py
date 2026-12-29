"""本进程内的会话历史存储。

当前版本使用内存字典，适合单进程开发部署。它保存的是转写文本，不保存
音频；进程重启后历史会丢失。后续可在不改变桥接层接口的前提下替换为 Redis
或数据库实现。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage


@dataclass(slots=True)
class SessionMemory:
    """单个会话的消息历史，以及用于去掉重复转写的最近一条记录。"""

    session_id: str
    history: list[BaseMessage] = field(default_factory=list)
    _last_user_text: str | None = None
    _last_assistant_text: str | None = None

    def add_user(self, text: str) -> None:
        """追加用户文本；增量转写完成事件可能重复，因此按连续相同内容去重。"""
        cleaned = text.strip()
        if not cleaned or cleaned == self._last_user_text:
            return
        self.history.append(HumanMessage(content=cleaned))
        self._last_user_text = cleaned

    def add_assistant(self, text: str) -> None:
        """追加助手文本，并抑制同一条最终转写被重复写入。"""
        cleaned = text.strip()
        if not cleaned or cleaned == self._last_assistant_text:
            return
        self.history.append(AIMessage(content=cleaned))
        self._last_assistant_text = cleaned

    def snapshot(self) -> list[dict[str, str]]:
        """返回适合 REST/JSON 序列化的历史副本。"""
        result: list[dict[str, str]] = []
        for message in self.history:
            role = "user" if isinstance(message, HumanMessage) else "assistant"
            result.append({"role": role, "content": str(message.content)})
        return result


class SessionStore:
    """会话内存的进程级注册表，按 ``session_id`` 查找和删除。"""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionMemory] = {}

    def create(self, session_id: str) -> SessionMemory:
        """创建会话；调用方负责保证 ``session_id`` 在进程内唯一。"""
        memory = SessionMemory(session_id=session_id)
        self._sessions[session_id] = memory
        return memory

    def get(self, session_id: str) -> SessionMemory | None:
        """按 ID 查找会话，不存在时返回 ``None``。"""
        return self._sessions.get(session_id)

    def delete(self, session_id: str) -> None:
        """删除会话；重复删除不会报错。"""
        self._sessions.pop(session_id, None)


session_store = SessionStore()


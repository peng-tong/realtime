from __future__ import annotations

from dataclasses import dataclass, field

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage


@dataclass(slots=True)
class SessionMemory:
    session_id: str
    history: list[BaseMessage] = field(default_factory=list)
    _last_user_text: str | None = None
    _last_assistant_text: str | None = None

    def add_user(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or cleaned == self._last_user_text:
            return
        self.history.append(HumanMessage(content=cleaned))
        self._last_user_text = cleaned

    def add_assistant(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or cleaned == self._last_assistant_text:
            return
        self.history.append(AIMessage(content=cleaned))
        self._last_assistant_text = cleaned

    def snapshot(self) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        for message in self.history:
            role = "user" if isinstance(message, HumanMessage) else "assistant"
            result.append({"role": role, "content": str(message.content)})
        return result


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionMemory] = {}

    def create(self, session_id: str) -> SessionMemory:
        memory = SessionMemory(session_id=session_id)
        self._sessions[session_id] = memory
        return memory

    def get(self, session_id: str) -> SessionMemory | None:
        return self._sessions.get(session_id)

    def delete(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)


session_store = SessionStore()


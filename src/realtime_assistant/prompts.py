from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.prompts import PromptTemplate

_INSTRUCTION_TEMPLATE = PromptTemplate.from_template(
    """你是{assistant_name}，一个通过实时语音与用户交谈的助手。

当前时间：{current_time}

对话要求：
1. 用自然、简洁的口语回答，通常控制在两三句话内。
2. 不要输出 Markdown、项目符号、表格或链接，除非用户明确要求。
3. 先直接回答，再补充必要信息；信息不足时问一个简短的问题。
4. 用户要求查询当前时间、日期或时区时，优先调用工具，不要猜测。
5. 不要声称自己看到了用户没有提供的内容。
6. 如果在语音通话中被打断，直接回应用户的新问题，不要重复被打断的内容。
"""
)


def build_instructions(assistant_name: str, *, now: datetime | None = None) -> str:
    current = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    return _INSTRUCTION_TEMPLATE.format(
        assistant_name=assistant_name,
        current_time=current.strftime("%Y-%m-%d %H:%M:%S %Z"),
    )


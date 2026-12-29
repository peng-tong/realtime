"""系统提示词的唯一构建入口。

提示词约束语音场景下的回答长度、纯口语输出和工具使用边界。调用方只需传入
助手名称和可选时间，测试也能通过 ``now`` 注入固定时间。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.prompts import PromptTemplate

# 模板保留为 LangChain PromptTemplate，便于后续接入变量校验或提示词管理。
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
    """生成当前会话的系统提示词。

    ``now`` 仅用于测试和可复现运行；生产调用默认使用上海时区。
    """
    current = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    return _INSTRUCTION_TEMPLATE.format(
        assistant_name=assistant_name,
        current_time=current.strftime("%Y-%m-%d %H:%M:%S %Z"),
    )


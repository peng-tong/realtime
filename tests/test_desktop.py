from datetime import datetime

from realtime_assistant.desktop.app import format_message_time


def test_message_time_includes_milliseconds() -> None:
    value = datetime(2026, 12, 23, 18, 49, 56, 927123)
    assert format_message_time(value) == "18:49:56.927"

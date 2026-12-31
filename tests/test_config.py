from realtime_assistant.config import Settings


def make_settings(**overrides: str) -> Settings:
    values = {
        "DASHSCOPE_API_KEY": "test-key",
        "DASHSCOPE_REGION": "beijing",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_default_realtime_url() -> None:
    settings = make_settings()
    assert settings.resolved_base_url == "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
    assert settings.is_configured is True


def test_workspace_realtime_url() -> None:
    settings = make_settings(DASHSCOPE_WORKSPACE_ID="ws-123")
    assert (
        settings.resolved_base_url
        == "wss://ws-123.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime"
    )


def test_singapore_url() -> None:
    settings = make_settings(DASHSCOPE_REGION="singapore")
    assert (
        settings.resolved_base_url
        == "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime"
    )


def test_public_config_hides_secret() -> None:
    settings = make_settings()
    payload = settings.public_config(tools=["get_current_time"])
    assert payload["ready"] is True
    assert "DASHSCOPE_API_KEY" not in str(payload)
    assert payload["audio"]["input"]["sample_rate"] == 16000


def test_embedding_key_is_independent_and_falls_back() -> None:
    fallback = make_settings()
    assert fallback.resolved_hospital_embedding_api_key == "test-key"

    dedicated = make_settings(HOSPITAL_EMBEDDING_API_KEY="embedding-key")
    assert dedicated.resolved_hospital_embedding_api_key == "embedding-key"
    assert dedicated.api_key == "test-key"

    payload = dedicated.public_config(tools=[])
    assert "embedding-key" not in str(payload)


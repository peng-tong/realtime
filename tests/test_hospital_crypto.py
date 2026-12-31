import base64

import pytest

from realtime_assistant.hospital.crypto import (
    FieldCipher,
    FieldEncryptionError,
    decrypt_phone,
    encrypt_phone,
    generate_field_key,
    mask_name,
    mask_phone,
    normalize_phone,
)


@pytest.fixture(autouse=True)
def _field_key(monkeypatch: pytest.MonkeyPatch):
    key = generate_field_key()
    monkeypatch.setenv("HOSPITAL_FIELD_KEY", key)
    return key


def test_generated_key_is_32_byte_base64() -> None:
    key = generate_field_key()
    assert len(base64.b64decode(key)) == 32


def test_phone_encryption_round_trip_and_format() -> None:
    encrypted = encrypt_phone("138 1234 5678")
    assert encrypted.startswith("v1.")
    assert "13812345678" not in encrypted
    assert decrypt_phone(encrypted) == "13812345678"


def test_each_encryption_uses_fresh_nonce() -> None:
    assert encrypt_phone("13812345678") != encrypt_phone("13812345678")


def test_wrong_key_fails_to_decrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    encrypted = encrypt_phone("13812345678")
    monkeypatch.setenv("HOSPITAL_FIELD_KEY", generate_field_key())
    with pytest.raises(FieldEncryptionError, match="解密失败"):
        decrypt_phone(encrypted)


def test_invalid_phone_rejected_before_encryption() -> None:
    with pytest.raises(ValueError, match="手机号格式"):
        encrypt_phone("12345")
    with pytest.raises(ValueError, match="手机号格式"):
        normalize_phone("abcdefghijk")


def test_display_masking() -> None:
    assert mask_phone("13812345678") == "138****5678"
    assert mask_name("张三") == "张*"
    assert mask_name("欧阳夏") == "欧**"
    assert mask_name("") == "匿名用户"


def test_missing_key_is_actionable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HOSPITAL_FIELD_KEY", raising=False)
    with pytest.raises(FieldEncryptionError, match="HOSPITAL_FIELD_KEY"):
        encrypt_phone("13812345678")


def test_ciphertext_version_is_validated() -> None:
    cipher = FieldCipher(generate_field_key())
    with pytest.raises(FieldEncryptionError, match="版本"):
        decrypt_phone("v2.abc.def", cipher)

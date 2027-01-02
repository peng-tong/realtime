"""患者敏感字段的应用层加密与脱敏工具。

手机号使用 AES-GCM 加密后入库，密钥由服务启动时从 ``HOSPITAL_FIELD_KEY``
注入 ``FieldCipher``。这里刻意不把密钥写入数据库或日志。
"""

from __future__ import annotations

import base64
import os
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_KEY_PATTERN = re.compile(r"^[A-Za-z0-9+/]{43}=$")


class FieldEncryptionError(RuntimeError):
    """字段加密配置或数据异常。"""


def generate_field_key() -> str:
    """生成可直接写入 ``HOSPITAL_FIELD_KEY`` 的 32 字节 Base64 密钥。"""
    return base64.b64encode(AESGCM.generate_key(bit_length=256)).decode("ascii")


class FieldCipher:
    """患者字段加密器；由服务启动时注入密钥，不在运行中读取环境变量。"""

    def __init__(self, key_b64: str) -> None:
        self._aes = AESGCM(self._parse_key(key_b64))

    @staticmethod
    def _parse_key(key_b64: str) -> bytes:
        raw = str(key_b64 or "").strip()
        if not raw:
            raise FieldEncryptionError(
                "服务端缺少 HOSPITAL_FIELD_KEY，无法加密患者手机号，请在 .env 中配置后重启"
            )
        if not _KEY_PATTERN.fullmatch(raw):
            raise FieldEncryptionError(
                "HOSPITAL_FIELD_KEY 格式不正确，应为 32 字节 Base64 密钥"
            )
        try:
            key = base64.b64decode(raw.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError) as exc:
            raise FieldEncryptionError("HOSPITAL_FIELD_KEY 不是合法 Base64") from exc
        if len(key) != 32:
            raise FieldEncryptionError("HOSPITAL_FIELD_KEY 解码后必须为 32 字节")
        return key

    def encrypt_phone(self, phone: str) -> str:
        """加密手机号，输出 ``v1.<nonce>.<ciphertext>`` 便于后续密钥轮换。"""
        cleaned = normalize_phone(phone)
        nonce = os.urandom(12)
        ciphertext = self._aes.encrypt(
            nonce,
            cleaned.encode("utf-8"),
            b"hospital-patient-phone-v1",
        )
        return (
            "v1."
            + base64.b64encode(nonce).decode("ascii")
            + "."
            + base64.b64encode(ciphertext).decode("ascii")
        )

    def decrypt_phone(self, payload: str) -> str:
        """解密数据库中的手机号密文。"""
        try:
            version, nonce_b64, cipher_b64 = payload.split(".", 2)
        except ValueError as exc:
            raise FieldEncryptionError("手机号密文格式不正确") from exc
        if version != "v1":
            raise FieldEncryptionError(f"不支持的手机号密文版本：{version}")
        try:
            nonce = base64.b64decode(nonce_b64.encode("ascii"), validate=True)
            ciphertext = base64.b64decode(cipher_b64.encode("ascii"), validate=True)
            plaintext = self._aes.decrypt(
                nonce,
                ciphertext,
                b"hospital-patient-phone-v1",
            )
        except (ValueError, UnicodeEncodeError) as exc:
            raise FieldEncryptionError("手机号密文无法解析") from exc
        except Exception as exc:
            raise FieldEncryptionError(
                "手机号密文解密失败，请检查 HOSPITAL_FIELD_KEY"
            ) from exc
        return plaintext.decode("utf-8")


def _legacy_cipher() -> FieldCipher:
    key = os.environ.get("HOSPITAL_FIELD_KEY")
    if not key:
        raise FieldEncryptionError(
            "服务端缺少 HOSPITAL_FIELD_KEY，无法加密患者手机号，请在 .env 中配置后重启"
        )
    return FieldCipher(key)


def encrypt_phone(phone: str, cipher: FieldCipher | None = None) -> str:
    """便捷函数；服务运行时应传入已注入的 ``FieldCipher``。"""
    return (cipher or _legacy_cipher()).encrypt_phone(phone)


def decrypt_phone(payload: str, cipher: FieldCipher | None = None) -> str:
    """便捷函数；服务运行时应传入已注入的 ``FieldCipher``。"""
    return (cipher or _legacy_cipher()).decrypt_phone(payload)


def normalize_phone(phone: str) -> str:
    """清洗手机号输入，只保留数字并校验大陆 11 位手机号。"""
    cleaned = re.sub(r"[\s\-()]", "", str(phone))
    if not re.fullmatch(r"1\d{10}", cleaned):
        raise ValueError("手机号格式不正确，请输入 11 位大陆手机号")
    return cleaned


def mask_phone(phone: str) -> str:
    """返回 ``138****5678`` 形式的展示值。"""
    cleaned = normalize_phone(phone)
    return f"{cleaned[:3]}****{cleaned[-4:]}"


def mask_name(name: str) -> str:
    """姓名脱敏：两字名保留姓，其余将除首字外的字符替换为 ``*``。"""
    cleaned = str(name).strip()
    if not cleaned:
        return "匿名用户"
    return cleaned[0] + "*" * max(1, len(cleaned) - 1)

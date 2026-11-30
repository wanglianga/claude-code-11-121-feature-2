"""模拟签发端的 Ed25519 签名与终端侧公钥验证。

边界（本题约束）：
- 私钥只存在于「本地模拟签发端」，落盘在数据目录，绝不下发给终端；
- 终端只内置验证公钥，验签不通过或票包到期一律不得离线放行；
- 不模拟任何真实票务系统的密钥体系，仅为本演示自签一对密钥。
"""
import json
import os

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from ..config import OFFLINE_DATA_DIR

_KEY_DIR = os.path.join(OFFLINE_DATA_DIR, "issuer")
_PRIVATE_KEY_PATH = os.path.join(_KEY_DIR, "ed25519_private.pem")
_PUBLIC_KEY_PATH = os.path.join(_KEY_DIR, "ed25519_public.pem")


def canonical_bytes(payload: dict) -> bytes:
    """确定性序列化：排序键、紧凑分隔，保证签发与验签逐字节一致。"""
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _ensure_keypair() -> Ed25519PrivateKey:
    """签发端启动时确保本地有且仅有一对演示密钥（幂等，不覆盖已有私钥）。"""
    os.makedirs(_KEY_DIR, exist_ok=True)
    if os.path.exists(_PRIVATE_KEY_PATH):
        with open(_PRIVATE_KEY_PATH, "rb") as f:
            return serialization.load_pem_private_key(f.read(), password=None)
    private_key = Ed25519PrivateKey.generate()
    with open(_PRIVATE_KEY_PATH, "wb") as f:
        f.write(
            private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    public_key = private_key.public_key()
    with open(_PUBLIC_KEY_PATH, "wb") as f:
        f.write(
            public_key.public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
    try:
        os.chmod(_PRIVATE_KEY_PATH, 0o600)
    except OSError:
        pass
    return private_key


def public_key_pem() -> str:
    """终端内置的验证公钥（PEM 文本）。"""
    _ensure_keypair()
    with open(_PUBLIC_KEY_PATH, "r", encoding="utf-8") as f:
        return f.read()


def sign_payload(payload: dict) -> str:
    """签发端用私钥对票包载荷签名，返回 hex。"""
    private_key = _ensure_keypair()
    signature = private_key.sign(canonical_bytes(payload))
    return signature.hex()


def verify_payload(payload: dict, signature_hex: str) -> bool:
    """终端用内置公钥验签。任何异常都视为验签失败（拒绝离线放行）。"""
    try:
        public_key = serialization.load_pem_public_key(
            public_key_pem().encode("utf-8")
        )
        if not isinstance(public_key, Ed25519PublicKey):
            return False
        public_key.verify(bytes.fromhex(signature_hex), canonical_bytes(payload))
        return True
    except (InvalidSignature, ValueError, TypeError, OSError):
        return False

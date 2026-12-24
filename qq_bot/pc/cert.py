"""服务端身份：首次启动生成自签证书，之后一直沿用。

客户端只比对证书指纹，不看有效期和主机名；换证书意味着所有电脑重新绑定。
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

if TYPE_CHECKING:
    from pathlib import Path

CERT_NAME = "cert.pem"
KEY_NAME = "key.pem"
_COMMON_NAME = "qq-bot-pc-link"
_VALID_DAYS = 36500
_KEY_MODE = 0o600
_CERT_MODE = 0o644


@dataclass(frozen=True)
class ServerIdentity:
    cert_path: Path
    key_path: Path
    fingerprint: str  # 证书 DER 的 sha256（小写十六进制）


def _write_file(path: Path, data: bytes, mode: int) -> None:
    """写临时文件再替换；权限在创建时就给定，私钥不会短暂可读。"""
    temp = path.with_name(path.name + ".tmp")
    temp.unlink(missing_ok=True)
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    temp.replace(path)


def _generate(cert_path: Path, key_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, _COMMON_NAME)])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=_VALID_DAYS))
        .sign(key, hashes.SHA256())
    )
    _write_file(
        key_path,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        _KEY_MODE,
    )
    # 证书最后写：它存在就表示这一对文件已经完整
    _write_file(
        cert_path,
        certificate.public_bytes(serialization.Encoding.PEM),
        _CERT_MODE,
    )


def ensure_identity(data_dir: Path) -> ServerIdentity:
    """读取或生成证书。

    证书在而私钥丢失、或文件损坏时抛异常，不悄悄换一张新证书。
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    cert_path = data_dir / CERT_NAME
    key_path = data_dir / KEY_NAME
    if not cert_path.exists():
        _generate(cert_path, key_path)
    elif not key_path.exists():
        msg = f"{data_dir} 里有证书但没有私钥，请从备份恢复"
        raise FileNotFoundError(msg)
    key_path.chmod(_KEY_MODE)
    certificate = x509.load_pem_x509_certificate(cert_path.read_bytes())
    der = certificate.public_bytes(serialization.Encoding.DER)
    return ServerIdentity(cert_path, key_path, hashlib.sha256(der).hexdigest())

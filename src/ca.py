from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def _write_pem(path: Path, data: bytes) -> None:
    path.write_bytes(data)


def generate_ca(state_dir: str | Path) -> tuple[Path, Path]:
    """Создаёт self-signed CA (ECDSA P-256): ca.key + ca.crt."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    key_path = state_dir / "ca.key"
    cert_path = state_dir / "ca.crt"

    key = ec.generate_private_key(ec.SECP256R1())
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "NodeP2P Coursework"),
        x509.NameAttribute(NameOID.COMMON_NAME, "NodeP2P Test CA"),
    ])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    _write_pem(key_path, key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    _write_pem(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def load_ca(state_dir: str | Path):
    state_dir = Path(state_dir)
    key = serialization.load_pem_private_key(
        (state_dir / "ca.key").read_bytes(), password=None,
    )
    cert = x509.load_pem_x509_certificate((state_dir / "ca.crt").read_bytes())
    return key, cert


def issue_node_certificate(state_dir: str | Path, node_id: bytes,
                           ca_key, ca_cert) -> tuple[Path, Path]:
    """Выпускает TLS-сертификат узла. SAN = node://<node_id_hex>."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    key_path = state_dir / "tls.key"
    cert_path = state_dir / "tls.crt"

    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, node_id.hex()),
        ]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([
                x509.UniformResourceIdentifier(f"node://{node_id.hex()}"),
            ]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([
                ExtendedKeyUsageOID.SERVER_AUTH,
                ExtendedKeyUsageOID.CLIENT_AUTH,
            ]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    _write_pem(key_path, key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    _write_pem(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path
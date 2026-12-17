"""Self-signed certificate that identifies this laptop's receiver on the local network.

The certificate is created once per laptop and reused on every later start or reinstall.
Its SHA-256 fingerprint travels in the pairing QR code, so the phone trusts exactly this
certificate and nothing else; no certificate authority is involved.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime
import hashlib
import os
from pathlib import Path
import ssl
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from voice_for_terminal.config import ConfigError, load_config


CERT_FILENAME = "receiver-cert.pem"
KEY_FILENAME = "receiver-key.pem"
CERT_VALID_DAYS = 3650
HOST_ID_LENGTH = 8


@dataclass(frozen=True)
class TlsIdentity:
    cert_path: Path
    key_path: Path
    fingerprint: str  # lowercase hex SHA-256 of the DER certificate
    hostname: str  # mDNS name this receiver answers to, for example "vft-1a2b3c4d.local"


def _host_id(public_key: object) -> str:
    spki = public_key.public_bytes(  # type: ignore[attr-defined]
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(spki).hexdigest()[:HOST_ID_LENGTH]


def _write_private(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)


def _generate(cert_path: Path, key_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    hostname = f"vft-{_host_id(key.public_key())}.local"
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=CERT_VALID_DAYS))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname), x509.DNSName("localhost")]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    # Key first: a crash between the two writes leaves a key without a certificate,
    # which load_identity treats as missing and regenerates.
    _write_private(
        key_path,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    _write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))


def _read_identity(cert_path: Path, key_path: Path) -> TlsIdentity | None:
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError):
        return None
    public_der = cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    key_der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    if public_der != key_der:
        return None
    return TlsIdentity(
        cert_path=cert_path,
        key_path=key_path,
        fingerprint=cert.fingerprint(hashes.SHA256()).hex(),
        hostname=f"vft-{_host_id(cert.public_key())}.local",
    )


def load_identity(tls_dir: Path) -> TlsIdentity | None:
    """Return the identity stored in `tls_dir`, or None when it is missing or unusable."""
    return _read_identity(tls_dir / CERT_FILENAME, tls_dir / KEY_FILENAME)


def ensure_identity(tls_dir: Path) -> TlsIdentity:
    """Return this laptop's identity, creating the certificate and key on first use."""
    identity = load_identity(tls_dir)
    if identity is not None:
        return identity
    tls_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(tls_dir, 0o700)
    _generate(tls_dir / CERT_FILENAME, tls_dir / KEY_FILENAME)
    identity = load_identity(tls_dir)
    if identity is None:
        raise ConfigError(f"Could not create a usable certificate in {tls_dir}")
    return identity


def server_ssl_context(identity: TlsIdentity) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(identity.cert_path, identity.key_path)
    return context


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m voice_for_terminal.tls",
        description="Create this laptop's receiver certificate if it does not exist yet.",
    )
    parser.add_argument("--config", help="Path to config.toml")
    args = parser.parse_args(argv)
    try:
        identity = ensure_identity(load_config(config_path=args.config).tls_dir)
    except (ConfigError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Receiver certificate: {identity.cert_path} (fingerprint {identity.fingerprint})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

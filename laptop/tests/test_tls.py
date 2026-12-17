"""Tests for the receiver's self-signed certificate: creation, reuse and permissions."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import ssl
import stat

from cryptography import x509
import pytest

from voice_for_terminal import tls


def test_first_use_creates_certificate_and_private_key(tmp_path: Path) -> None:
    identity = tls.ensure_identity(tmp_path / "tls")

    assert identity.cert_path.is_file()
    assert identity.key_path.is_file()
    assert identity.hostname.startswith("vft-") and identity.hostname.endswith(".local")
    assert len(identity.fingerprint) == 64
    int(identity.fingerprint, 16)  # lowercase hex

    der = ssl.PEM_cert_to_DER_cert(identity.cert_path.read_text(encoding="utf-8"))
    assert identity.fingerprint == hashlib.sha256(der).hexdigest()

    cert = x509.load_der_x509_certificate(der)
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert identity.hostname in names.get_values_for_type(x509.DNSName)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_private_key_is_only_readable_by_the_owner(tmp_path: Path) -> None:
    identity = tls.ensure_identity(tmp_path / "tls")

    assert stat.S_IMODE(identity.key_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(identity.cert_path.parent.stat().st_mode) == 0o700
    assert list(identity.key_path.parent.glob("*.tmp")) == []


def test_existing_certificate_is_reused_unchanged(tmp_path: Path) -> None:
    first = tls.ensure_identity(tmp_path / "tls")
    cert_bytes = first.cert_path.read_bytes()
    key_bytes = first.key_path.read_bytes()

    second = tls.ensure_identity(tmp_path / "tls")

    assert second == first
    assert first.cert_path.read_bytes() == cert_bytes
    assert first.key_path.read_bytes() == key_bytes


@pytest.mark.parametrize("missing", [tls.CERT_FILENAME, tls.KEY_FILENAME])
def test_incomplete_pair_is_replaced_by_a_fresh_one(tmp_path: Path, missing: str) -> None:
    first = tls.ensure_identity(tmp_path / "tls")
    (tmp_path / "tls" / missing).unlink()
    assert tls.load_identity(tmp_path / "tls") is None

    second = tls.ensure_identity(tmp_path / "tls")

    assert second.fingerprint != first.fingerprint
    assert tls.load_identity(tmp_path / "tls") == second


def test_key_that_does_not_match_the_certificate_is_replaced(tmp_path: Path) -> None:
    first = tls.ensure_identity(tmp_path / "tls")
    other = tls.ensure_identity(tmp_path / "other")
    first.key_path.write_bytes(other.key_path.read_bytes())

    assert tls.load_identity(tmp_path / "tls") is None
    assert tls.ensure_identity(tmp_path / "tls").fingerprint != first.fingerprint


def test_each_laptop_gets_its_own_name_and_fingerprint(tmp_path: Path) -> None:
    one = tls.ensure_identity(tmp_path / "one")
    two = tls.ensure_identity(tmp_path / "two")

    assert one.hostname != two.hostname
    assert one.fingerprint != two.fingerprint


def test_cli_creates_certificate_next_to_the_config_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.toml"
    config.write_text('token = "t"\n', encoding="utf-8")

    assert tls.main(["--config", str(config)]) == 0
    first = tls.load_identity(tmp_path / "tls")
    assert first is not None
    assert first.fingerprint in capsys.readouterr().out

    assert tls.main(["--config", str(config)]) == 0
    assert tls.load_identity(tmp_path / "tls") == first

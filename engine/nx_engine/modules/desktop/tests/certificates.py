"""Certificates of a made-up company for a server on this computer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

COMPANY = "Sample company (made up)"


def make_certificate(
    folder: Path,
    *,
    names: tuple[str, ...] = ("localhost",),
    ends_in: timedelta = timedelta(days=1),
) -> tuple[Path, Path]:
    """Returns the file of a server on this computer, and the one of the company that signed it."""
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    root_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())

    def named(text: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, text)])

    def signed(subject: str, public: Any, extension: x509.ExtensionType, authority: bool) -> Any:
        made = (
            x509.CertificateBuilder()
            .subject_name(named(subject))
            .issuer_name(named(COMPANY))
            .public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=10))
            .not_valid_after(now + (timedelta(days=1) if authority else ends_in))
            .add_extension(x509.BasicConstraints(authority, None), critical=True)
            .add_extension(extension, critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), False
            )
        )
        # macOS accepts no server without it: https://support.apple.com/en-us/103769
        if not authority:
            use = x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH])
            made = made.add_extension(use, critical=False)
        return made.sign(root_key, hashes.SHA256())

    root = signed(
        COMPANY,
        root_key.public_key(),
        x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()),
        True,
    )
    alternatives = x509.SubjectAlternativeName([x509.DNSName(name) for name in names])
    leaf = signed("server", key.public_key(), alternatives, False)
    pem = serialization.Encoding.PEM
    plain = serialization.NoEncryption()
    server_file, company_file = folder / "server.pem", folder / "company.pem"
    company_file.write_bytes(root.public_bytes(pem))
    server_file.write_bytes(
        leaf.public_bytes(pem) + key.private_bytes(pem, serialization.PrivateFormat.PKCS8, plain)
    )
    return server_file, company_file

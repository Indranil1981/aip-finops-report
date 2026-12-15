"""Trust the company proxy's certificate (Zscaler) for outbound HTTPS, the same way as the platform's DSP Function App.

Before each run of a function that calls out, build_ca_bundle() writes /tmp/ca-bundle.pem with the system's trusted
certificates (/usr/lib/ssl/cert.pem) plus the company certificates from two places:
  /var/ssl/certs/*.der  certificates uploaded to the Function App (Settings > Certificates > Public key certificates,
                        "Accessible to app code"), as in DSP
  api/certs/            certificates shipped with the code (.pem, .crt, .cer, .der)
use_ca_bundle() then points SSL_CERT_FILE (Python's ssl, smtplib) and REQUESTS_CA_BUNDLE (requests, the Azure SDK) at it.
If the bundle can't be created, it logs the error and the run stops, as in DSP.

Differences from DSP's code: the shipped folder is read too, and each certificate is added as PEM. A bundle is a PEM
(text) file, and OpenSSL silently skips raw DER (binary) data in it, so DSP's unconverted .der files aren't trusted.
"""

from __future__ import annotations

import logging
import os
import ssl
from pathlib import Path

log = logging.getLogger("aip.finops.report")

SYSTEM_CA = "/usr/lib/ssl/cert.pem"
CUSTOM_CA_DIR = "/var/ssl/certs"
SHIPPED_CA_DIR = str(
    Path(__file__).resolve().parents[1] / "certs"
)  # api/certs, in the code package
SHIPPED_SUFFIXES = (".pem", ".crt", ".cer", ".der")
OUTPUT_PATH = "/tmp/ca-bundle.pem"
STATUS = {
    "extraCertificates": 0,
    "error": None,
}  # the last build; used in notes and /api/health


def _as_pem(data: bytes) -> bytes:
    if b"-----BEGIN CERTIFICATE-----" in data:
        return data.strip()  # already PEM
    return ssl.DER_cert_to_PEM_cert(data).encode("ascii").strip()  # DER (binary) -> PEM


def _company_certs(custom_ca_dir: str, shipped_ca_dir: str) -> list:
    certs = sorted(Path(custom_ca_dir).glob("*.der"))
    shipped = Path(shipped_ca_dir)
    if shipped.is_dir():
        certs += sorted(
            f
            for f in shipped.iterdir()
            if f.is_file() and f.suffix.lower() in SHIPPED_SUFFIXES
        )
    return certs


def build_ca_bundle(
    system_ca: str = SYSTEM_CA,
    custom_ca_dir: str = CUSTOM_CA_DIR,
    output_path: str = OUTPUT_PATH,
    shipped_ca_dir: str = SHIPPED_CA_DIR,
) -> str:
    log.info("Creating custom CA bundle")
    certs = _company_certs(custom_ca_dir, shipped_ca_dir)
    with open(output_path, "wb") as f_out:
        with open(system_ca, "rb") as f_in:
            ca_content = f_in.read()
            f_out.write(ca_content)
            f_out.write(b"\n")

        for cert in certs:
            with open(cert, "rb") as f:
                f_out.write(b"\n")
                f_out.write(
                    _as_pem(f.read())
                )  # DSP writes f.read() as is (DER isn't read)
                f_out.write(b"\n")
    STATUS["extraCertificates"] = len(certs)
    return output_path


def use_ca_bundle() -> str | None:
    """What DSP's function does before its calls. Returns the bundle's path, or None if it couldn't be created
    (the caller then stops its run)."""
    try:
        ca_bundle_path = build_ca_bundle(
            SYSTEM_CA, CUSTOM_CA_DIR, OUTPUT_PATH, SHIPPED_CA_DIR
        )
    except Exception as err:  # noqa: BLE001 - logged; the run stops
        log.error("ERROR during creation of custom CA bundle")
        log.error("ERROR: %s", err)
        STATUS["error"] = f"{type(err).__name__}: {err}"
        return None
    STATUS["error"] = None
    os.environ["SSL_CERT_FILE"] = ca_bundle_path
    os.environ["REQUESTS_CA_BUNDLE"] = ca_bundle_path
    return ca_bundle_path


def company_certificates() -> int:
    """How many company certificates the code can see, uploaded plus shipped (for /api/health)."""
    return len(_company_certs(CUSTOM_CA_DIR, SHIPPED_CA_DIR))


def issuer_of(host: str, port: int = 443, timeout: float = 5.0) -> str | None:
    """Who issued the certificate this machine receives from host (without verifying it): shows which certificate
    authority a TLS-inspecting proxy uses. Returns None if it can't be read. Used only to explain a failed check."""
    try:
        import socket

        from cryptography import x509

        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls_sock:
                der = tls_sock.getpeercert(binary_form=True)
        return x509.load_der_x509_certificate(der).issuer.rfc4514_string()
    except Exception:  # noqa: BLE001 - only a diagnostic
        return None

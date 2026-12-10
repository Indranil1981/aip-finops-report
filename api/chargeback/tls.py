"""Trust the company proxy's certificate (Zscaler) for the Function App's outbound HTTPS.

The app's outbound traffic to Azure's public APIs (Azure Monitor, Log Analytics) and to the mail server passes through
Zscaler, which inspects TLS with its own certificate. Python's standard list of trusted certificates doesn't include
it, so those calls fail with certificate errors (measured usage then falls back to the agreed rule, with a warning).

At start-up, build_ca_bundle() writes one file with the standard public certificates (certifi's, as requests and the
Azure SDK use) plus every certificate in api/certs/ (PEM or DER: .pem, .crt, .cer), and points SSL_CERT_FILE (Python's
ssl, smtplib) and REQUESTS_CA_BUNDLE (requests, the Azure SDK) at it. With no certificate files there, nothing changes.
The same approach as the platform's DSP Function App.
"""
from __future__ import annotations

import logging
import os
import ssl
import tempfile
from pathlib import Path

log = logging.getLogger("aip.finops.report")

CERT_SUFFIXES = (".pem", ".crt", ".cer")
CERTS_DIR = Path(__file__).resolve().parents[1] / "certs"          # api/certs, shipped in the code package
BUNDLE_PATH = Path(tempfile.gettempdir()) / "aip-finops-ca-bundle.pem"


def standard_bundle() -> str | None:
    """The standard public certificates: certifi's bundle if installed, else the system's."""
    try:
        import certifi
        if os.path.isfile(certifi.where()):
            return certifi.where()
    except ImportError:
        pass
    paths = ssl.get_default_verify_paths()
    for p in (paths.cafile, paths.openssl_cafile, "/etc/ssl/certs/ca-certificates.crt"):
        if p and os.path.isfile(p):
            return p
    return None


def _as_pem(path: Path) -> str:
    data = path.read_bytes()
    text = data.decode("ascii", errors="ignore")
    if "-----BEGIN CERTIFICATE-----" in text:
        return text.strip()
    if data[:1] == b"\x30":                                          # DER (binary): convert to PEM
        return ssl.DER_cert_to_PEM_cert(data).strip()
    raise ValueError(f"{path.name} is neither a PEM nor a DER certificate")


def build_ca_bundle(certs_dir: Path = CERTS_DIR, output: Path = BUNDLE_PATH, env=None,
                    base: str | None = None) -> str | None:
    """Writes the combined bundle and sets the two environment variables. Returns its path, or None when there are no
    extra certificates (nothing is changed then)."""
    env = os.environ if env is None else env
    certs_dir = Path(certs_dir)
    extra = sorted(f for f in certs_dir.glob("*") if f.is_file() and f.suffix.lower() in CERT_SUFFIXES) \
        if certs_dir.is_dir() else []
    if not extra:
        return None
    parts = []
    base = base if base is not None else standard_bundle()
    if base:
        parts.append(Path(base).read_text(encoding="ascii", errors="ignore").strip())
    parts += [_as_pem(f) for f in extra]
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(parts) + "\n", encoding="ascii")
    env["SSL_CERT_FILE"] = str(output)
    env["REQUESTS_CA_BUNDLE"] = str(output)
    log.info("Outbound HTTPS trusts %d extra certificate(s) from %s (bundle: %s)",
             len(extra), certs_dir.name, output)
    return str(output)


def trust_company_proxy() -> str | None:
    """Called once when the app starts. Never stops the app: on failure it logs why, and outbound calls through the
    proxy then fail with explained certificate errors."""
    try:
        return build_ca_bundle()
    except Exception as exc:  # noqa: BLE001 - logged, the app still starts
        log.error("Could not add the company proxy's certificate for outbound HTTPS (%s: %s); calls through Zscaler "
                  "may fail with certificate errors. Check the files in api/certs.", type(exc).__name__, exc)
        return None

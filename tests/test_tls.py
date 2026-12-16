"""The company proxy's certificate (Zscaler) is trusted for outbound HTTPS, the same way as the platform's DSP Function App:
the CA bundle is built before each run (system list plus company certificates), and the run stops if that fails."""

import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import _paths  # noqa: F401
from chargeback import tls

SYSTEM_CA = next(
    (
        p
        for p in ("/usr/lib/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt")
        if os.path.isfile(p)
    ),
    None,
)


def make_cert(folder: Path, cn: str, name: str, der: bool = False) -> Path:
    """A real self-signed certificate (as a root CA is), saved as PEM or DER."""
    pem = folder / f"{name}.tmp"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-subj",
            f"/CN={cn}",
            "-keyout",
            str(folder / f"{name}.key"),
            "-out",
            str(pem),
        ],
        check=True,
        capture_output=True,
    )
    out = folder / name
    if der:
        subprocess.run(
            ["openssl", "x509", "-in", str(pem), "-outform", "der", "-out", str(out)],
            check=True,
            capture_output=True,
        )
    else:
        shutil.copy(pem, out)
    pem.unlink()
    (folder / f"{name}.key").unlink()
    return out


def names_in(bundle: str) -> set:
    ctx = ssl.create_default_context(cafile=bundle)
    return {
        dict(x[0] for x in c["subject"]).get("commonName") for c in ctx.get_ca_certs()
    }


@unittest.skipUnless(
    shutil.which("openssl") and SYSTEM_CA, "needs openssl and a system certificate list"
)
class BuildBundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.uploaded, self.shipped = self.tmp / "var-ssl-certs", self.tmp / "certs"
        self.uploaded.mkdir()
        self.shipped.mkdir()
        self.out = str(self.tmp / "ca-bundle.pem")

    def build(self):
        return tls.build_ca_bundle(
            SYSTEM_CA, str(self.uploaded), self.out, str(self.shipped)
        )

    def test_system_list_plus_uploaded_der_and_shipped_pem(self):
        make_cert(
            self.uploaded, "Uploaded Root CA", "A1B2C3.der", der=True
        )  # as the platform writes it
        make_cert(self.shipped, "Shipped Root CA", "zscaler-certificate.pem")
        (self.shipped / "README.md").write_text("a note, not a certificate")
        self.assertEqual(self.build(), self.out)
        names = names_in(self.out)
        self.assertTrue(
            {"Uploaded Root CA", "Shipped Root CA"} <= names
        )  # both trusted: DER converted to PEM
        self.assertGreater(len(names), 50)  # the system list is kept
        self.assertEqual(tls.STATUS["extraCertificates"], 2)

    def test_no_company_certificate_gives_the_system_list_only(self):
        self.build()
        self.assertGreater(len(names_in(self.out)), 50)
        self.assertEqual(tls.STATUS["extraCertificates"], 0)

    def test_raw_der_as_dsp_writes_it_would_be_ignored(self):
        """Why each certificate is converted: DSP's raw append leaves the certificate out of the bundle."""
        cert = make_cert(self.uploaded, "Raw Der CA", "X.der", der=True)
        raw = self.tmp / "raw.pem"
        raw.write_bytes(Path(SYSTEM_CA).read_bytes() + b"\n\n" + cert.read_bytes())
        self.assertNotIn("Raw Der CA", names_in(str(raw)))
        self.build()
        self.assertIn("Raw Der CA", names_in(self.out))


class UseBundle(unittest.TestCase):
    def test_success_sets_both_variables(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "system.pem").write_text(
            "-----BEGIN CERTIFICATE-----\nQkFTRQ==\n-----END CERTIFICATE-----\n"
        )
        with (
            mock.patch.object(tls, "SYSTEM_CA", str(tmp / "system.pem")),
            mock.patch.object(tls, "CUSTOM_CA_DIR", str(tmp / "none")),
            mock.patch.object(tls, "SHIPPED_CA_DIR", str(tmp / "none")),
            mock.patch.object(tls, "OUTPUT_PATH", str(tmp / "b.pem")),
            mock.patch.dict(os.environ, {}),
        ):
            self.assertEqual(tls.use_ca_bundle(), str(tmp / "b.pem"))
            self.assertEqual(os.environ["SSL_CERT_FILE"], str(tmp / "b.pem"))
            self.assertEqual(os.environ["REQUESTS_CA_BUNDLE"], str(tmp / "b.pem"))

    def test_failure_logs_dsps_lines_and_returns_none(self):
        with (
            mock.patch.object(tls, "SYSTEM_CA", "/nowhere/cert.pem"),
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.dict(tls.STATUS, {"extraCertificates": 0, "error": None}),
        ):
            os.environ.pop("REQUESTS_CA_BUNDLE", None)
            with self.assertLogs("aip.finops.report", "ERROR") as logs:
                self.assertIsNone(tls.use_ca_bundle())
            self.assertNotIn(
                "REQUESTS_CA_BUNDLE", os.environ
            )  # nothing set when it fails
            self.assertTrue(tls.STATUS["error"].startswith("FileNotFoundError"))
        self.assertEqual(
            logs.output[0],
            "ERROR:aip.finops.report:ERROR during creation of custom CA bundle",
        )
        self.assertTrue(logs.output[1].startswith("ERROR:aip.finops.report:ERROR: "))

    def test_health_count_includes_both_sources(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "up").mkdir()
        (tmp / "ship").mkdir()
        (tmp / "up" / "A1.der").write_bytes(b"\x30\x00")
        (tmp / "ship" / "z.pem").write_text("x")
        (tmp / "ship" / "README.md").write_text("x")
        with (
            mock.patch.object(tls, "CUSTOM_CA_DIR", str(tmp / "up")),
            mock.patch.object(tls, "SHIPPED_CA_DIR", str(tmp / "ship")),
        ):
            self.assertEqual(tls.company_certificates(), 2)

    def test_the_package_ships_the_certs_folder(self):
        self.assertTrue(Path(tls.SHIPPED_CA_DIR).is_dir())
        self.assertEqual(Path(tls.SHIPPED_CA_DIR).parent.name, "api")


@unittest.skipUnless(
    shutil.which("openssl") and SYSTEM_CA, "needs openssl and a system certificate list"
)
class ThroughAProxy(unittest.TestCase):
    """A server whose certificate a 'proxy root' signed, as Zscaler re-signs inspected traffic."""

    def setUp(self):
        import http.server

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

        def run(*a):
            return subprocess.run(list(a), check=True, capture_output=True)

        run(
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-subj",
            "/CN=Test Proxy Root CA",
            "-keyout",
            str(self.tmp / "ca.key"),
            "-out",
            str(self.tmp / "ca.pem"),
        )
        run(
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=localhost",
            "-keyout",
            str(self.tmp / "s.key"),
            "-out",
            str(self.tmp / "s.csr"),
        )
        (self.tmp / "ext.cnf").write_text("subjectAltName=IP:127.0.0.1\n")
        run(
            "openssl",
            "x509",
            "-req",
            "-in",
            str(self.tmp / "s.csr"),
            "-CA",
            str(self.tmp / "ca.pem"),
            "-CAkey",
            str(self.tmp / "ca.key"),
            "-CAcreateserial",
            "-days",
            "2",
            "-extfile",
            str(self.tmp / "ext.cnf"),
            "-out",
            str(self.tmp / "s.pem"),
        )
        self.srv = http.server.HTTPServer(
            ("127.0.0.1", 0),
            type(
                "H",
                (http.server.BaseHTTPRequestHandler,),
                {
                    "do_GET": lambda s: (s.send_response(200), s.end_headers()),
                    "log_message": lambda *a: None,
                },
            ),
        )
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(self.tmp / "s.pem"), str(self.tmp / "s.key"))
        self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"https://127.0.0.1:{self.srv.server_address[1]}/"

    def call(self):
        import urllib.error
        import urllib.request

        try:
            ctx = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE"))
            return urllib.request.urlopen(self.url, context=ctx, timeout=5).status
        except (ssl.SSLError, urllib.error.URLError):
            return "certificate error"

    def test_the_proxy_root_shipped_in_api_certs_makes_the_call_work(self):
        (self.tmp / "ship").mkdir()
        with (
            mock.patch.object(tls, "SYSTEM_CA", SYSTEM_CA),
            mock.patch.object(tls, "CUSTOM_CA_DIR", str(self.tmp / "none")),
            mock.patch.object(tls, "OUTPUT_PATH", str(self.tmp / "b.pem")),
            mock.patch.dict(os.environ, {}),
            mock.patch.object(tls, "SHIPPED_CA_DIR", str(self.tmp / "ship")),
        ):
            tls.use_ca_bundle()
            self.assertEqual(self.call(), "certificate error")  # without the proxy root
            shutil.copy(
                self.tmp / "ca.pem", self.tmp / "ship" / "zscaler-certificate.pem"
            )
            tls.use_ca_bundle()
            self.assertEqual(self.call(), 200)  # with it, through the per-run flow

    def test_issuer_of_names_the_proxy_root(self):
        self.assertEqual(
            tls.issuer_of("127.0.0.1", self.srv.server_address[1]),
            "CN=Test Proxy Root CA",
        )

    def test_an_unreachable_host_gives_none(self):
        self.assertIsNone(tls.issuer_of("127.0.0.1", 9, timeout=1))


if __name__ == "__main__":
    unittest.main()

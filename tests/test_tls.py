"""The company proxy's certificate (Zscaler) is trusted for outbound HTTPS, as in the platform's DSP Function App."""
import os
import shutil
import ssl
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _paths  # noqa: F401
from chargeback import tls

FAKE_PEM = "-----BEGIN CERTIFICATE-----\nTUlJQ0ZBS0VDRVJU\n-----END CERTIFICATE-----\n"


class BuildBundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.certs = self.tmp / "certs"; self.certs.mkdir()
        self.base = self.tmp / "base.pem"; self.base.write_text("-----BEGIN CERTIFICATE-----\nQkFTRQ==\n-----END CERTIFICATE-----\n")
        self.out = self.tmp / "out" / "bundle.pem"

    def build(self, env):
        return tls.build_ca_bundle(self.certs, self.out, env=env, base=str(self.base))

    def test_no_certificates_changes_nothing(self):
        (self.certs / "README.md").write_text("not a certificate")
        env = {}
        self.assertIsNone(self.build(env))
        self.assertEqual(env, {})
        self.assertFalse(self.out.exists())
        self.assertIsNone(tls.build_ca_bundle(self.tmp / "missing", self.out, env={}))

    def test_certificates_are_added_to_the_standard_ones_and_both_variables_set(self):
        (self.certs / "zscaler-root.pem").write_text(FAKE_PEM)
        (self.certs / "ZSCALER-INTERMEDIATE.CRT").write_text(FAKE_PEM.replace("RkFL", "SU5U"))
        env = {}
        path = self.build(env)
        text = self.out.read_text()
        self.assertEqual(path, str(self.out))
        self.assertEqual(env["SSL_CERT_FILE"], str(self.out))
        self.assertEqual(env["REQUESTS_CA_BUNDLE"], str(self.out))
        self.assertTrue(text.startswith("-----BEGIN CERTIFICATE-----\nQkFTRQ=="))       # the standard ones first
        self.assertEqual(text.count("BEGIN CERTIFICATE"), 3)

    def test_der_certificates_are_converted(self):
        (self.certs / "zscaler.cer").write_bytes(b"\x30\x82\x01\x0a" + b"\x00" * 20)    # DER starts with 0x30
        self.build({})
        self.assertEqual(self.out.read_text().count("BEGIN CERTIFICATE"), 2)

    def test_a_file_that_is_not_a_certificate_is_refused(self):
        (self.certs / "notes.pem").write_text("hello")
        with self.assertRaises(ValueError):
            self.build({})

    def test_start_up_never_crashes(self):
        with mock.patch.object(tls, "build_ca_bundle", side_effect=OSError("read-only disk")):
            with self.assertLogs("aip.finops.report", "ERROR") as logs:
                self.assertIsNone(tls.trust_company_proxy())
        self.assertIn("api/certs", logs.output[0])

    def test_the_package_ships_the_certs_folder(self):
        self.assertTrue(tls.CERTS_DIR.is_dir())
        self.assertEqual(tls.CERTS_DIR.name, "certs")
        self.assertEqual(tls.CERTS_DIR.parent.name, "api")


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class RealCertificate(unittest.TestCase):
    """With a genuine certificate: Python's ssl (smtplib) and requests (the Azure SDK) both trust the bundle."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "certs").mkdir()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                        "-subj", "/CN=Test Proxy Root CA", "-keyout", str(self.tmp / "key.pem"),
                        "-out", str(self.tmp / "certs" / "proxy-root.pem")], check=True, capture_output=True)
        self.out = self.tmp / "bundle.pem"

    def test_python_ssl_loads_the_proxy_certificate_with_the_public_ones(self):
        env = {}
        tls.build_ca_bundle(self.tmp / "certs", self.out, env=env)
        ctx = ssl.create_default_context(cafile=env["SSL_CERT_FILE"])
        subjects = [dict(x[0] for x in c["subject"]).get("commonName") for c in ctx.get_ca_certs()]
        self.assertIn("Test Proxy Root CA", subjects)
        self.assertGreater(len(subjects), 50)                         # the public roots are still trusted

    def test_requests_uses_the_bundle_from_the_environment(self):
        try:
            import requests
        except ImportError:
            self.skipTest("requests not installed")
        env = {}
        tls.build_ca_bundle(self.tmp / "certs", self.out, env=env)
        with mock.patch.dict(os.environ, env):
            settings = requests.Session().merge_environment_settings("https://management.azure.com", {}, None, True, None)
        self.assertEqual(settings["verify"], str(self.out))


if __name__ == "__main__":
    unittest.main()

"""Checks the Function App wiring: which functions exist, their triggers, and that each passes requests through.

When the real azure-functions package is installed (as in the pipeline), only a registration smoke test runs.
Without it (for example on a machine with no package access), a minimal stand-in is used, only for these tests.
"""

import enum
import importlib
import json
import sys
import types
import unittest

import _paths  # noqa: F401

try:
    import azure.functions  # noqa: F401

    REAL = True
except ImportError:
    REAL = False

    class AuthLevel(enum.Enum):
        ANONYMOUS = "anonymous"
        FUNCTION = "function"
        ADMIN = "admin"

    class HttpRequest:
        def __init__(
            self, method, url, headers=None, params=None, route_params=None, body=b""
        ):
            self.method, self.url, self.params, self._body = (
                method,
                url,
                params or {},
                body,
            )

        def get_json(self):
            if not self._body:
                raise ValueError("no body")
            return json.loads(self._body)

    class HttpResponse:
        def __init__(
            self, body=None, status_code=200, headers=None, mimetype=None, charset=None
        ):
            self.status_code, self.headers, self.mimetype = (
                status_code,
                headers or {},
                mimetype,
            )
            self._body = body.encode() if isinstance(body, str) else (body or b"")

        def get_body(self):
            return self._body

    class TimerRequest:
        def __init__(self, past_due=False):
            self.past_due = past_due

    class FunctionApp:
        def __init__(self, http_auth_level=AuthLevel.FUNCTION):
            self.default_auth, self.registered = http_auth_level, []

        def route(self, route, methods=None, auth_level=None):
            def deco(fn):
                self.registered.append(
                    {
                        "name": fn.__name__,
                        "type": "http",
                        "route": route,
                        "methods": methods,
                        "auth": auth_level or self.default_auth,
                    }
                )
                return fn

            return deco

        def timer_trigger(
            self, schedule, arg_name, run_on_startup=False, use_monitor=True
        ):
            def deco(fn):
                self.registered.append(
                    {
                        "name": fn.__name__,
                        "type": "timer",
                        "schedule": schedule,
                        "run_on_startup": run_on_startup,
                    }
                )
                return fn

            return deco

    fake = types.ModuleType("azure.functions")
    for name, obj in (
        ("AuthLevel", AuthLevel),
        ("HttpRequest", HttpRequest),
        ("HttpResponse", HttpResponse),
        ("TimerRequest", TimerRequest),
        ("FunctionApp", FunctionApp),
    ):
        setattr(fake, name, obj)
    sys.modules.setdefault("azure", types.ModuleType("azure"))
    sys.modules["azure.functions"] = fake

function_app = importlib.import_module("function_app")


@unittest.skipUnless(REAL, "real azure-functions package not installed")
class RealRegistration(unittest.TestCase):
    def test_four_functions_are_registered(self):
        def name(f):
            if hasattr(f, "get_function_name"):
                return f.get_function_name()
            return f.get_dict_repr().get("name")

        names = {name(f) for f in function_app.app.get_functions()}
        self.assertEqual(names, {"scheduled_report", "send_now", "report", "health"})


@unittest.skipIf(REAL, "uses the stand-in package")
class Wiring(unittest.TestCase):
    def setUp(self):
        self.reg = {f["name"]: f for f in function_app.app.registered}
        self.calls = []
        self._send, self._report, self._sched = (
            function_app.endpoints.send,
            function_app.endpoints.report,
            function_app.endpoints.scheduled,
        )

        def fake(kind):
            def f(*args, **kwargs):
                self.calls.append((kind, args, kwargs))
                return function_app.endpoints.Response(200, b'{"ok": true}')

            return f

        function_app.endpoints.send, function_app.endpoints.report = (
            fake("send"),
            fake("report"),
        )
        function_app.endpoints.scheduled = lambda past_due=False: self.calls.append(
            ("scheduled", past_due)
        )
        self._use = function_app.tls.use_ca_bundle
        function_app.tls.use_ca_bundle = lambda: (
            self.calls.append(("bundle",)) or "/tmp/ca-bundle.pem"
        )

    def tearDown(self):
        (
            function_app.endpoints.send,
            function_app.endpoints.report,
            function_app.endpoints.scheduled,
        ) = self._send, self._report, self._sched
        function_app.tls.use_ca_bundle = self._use

    def test_functions_and_triggers(self):
        self.assertEqual(
            set(self.reg), {"scheduled_report", "send_now", "report", "health"}
        )
        self.assertEqual(self.reg["scheduled_report"]["schedule"], "%REPORT_SCHEDULE%")
        self.assertFalse(self.reg["scheduled_report"]["run_on_startup"])
        self.assertEqual(
            (self.reg["send_now"]["route"], self.reg["send_now"]["methods"]),
            ("send", ["POST"]),
        )
        self.assertEqual(
            self.reg["send_now"]["auth"].name, "FUNCTION"
        )  # needs the function key
        self.assertEqual(self.reg["report"]["auth"].name, "FUNCTION")
        self.assertEqual(self.reg["health"]["auth"].name, "ANONYMOUS")

    def test_wrappers_pass_requests_through(self):
        fa = sys.modules["azure.functions"]
        r = function_app.send_now(
            fa.HttpRequest("POST", "/api/send", body=b'{"period": "2026-11"}')
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.calls[-1][1][1], {"period": "2026-11"})
        function_app.report(
            fa.HttpRequest("GET", "/api/report", params={"format": "xlsx"})
        )
        self.assertEqual(
            self.calls[-1][1], ({"format": "xlsx"}, {})
        )  # empty body tolerated
        function_app.scheduled_report(fa.TimerRequest(past_due=True))
        self.assertEqual(self.calls[-1], ("scheduled", True))
        body = json.loads(
            function_app.health(fa.HttpRequest("GET", "/api/health")).get_body()
        )
        self.assertEqual(body["status"], "ok")
        self.assertIsInstance(
            body["extraCertificates"], int
        )  # company certificates the code can see
        bundles = [c for c in self.calls if c == ("bundle",)]
        self.assertEqual(
            len(bundles), 3
        )  # built before each of the three runs, as in DSP

    def test_a_run_stops_when_the_bundle_cannot_be_created(self):
        """As in DSP: the error is logged by tls, and the function stops before doing any work."""
        fa = sys.modules["azure.functions"]
        function_app.tls.use_ca_bundle = lambda: None
        r = function_app.report(fa.HttpRequest("GET", "/api/report"))
        self.assertEqual(r.status_code, 500)
        self.assertEqual(json.loads(r.get_body())["kind"], "certificate")
        self.assertEqual(
            function_app.send_now(fa.HttpRequest("POST", "/api/send")).status_code, 500
        )
        self.assertIsNone(
            function_app.scheduled_report(fa.TimerRequest(past_due=False))
        )
        self.assertEqual(self.calls, [])  # report, send and the timer never ran


if __name__ == "__main__":
    unittest.main()

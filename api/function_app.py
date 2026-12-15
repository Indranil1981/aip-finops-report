"""Azure Functions app (Python v2 model): builds the chargeback Excel report, on a schedule or on request, and emails it.

Functions in this one app (the logic is in report/endpoints.py):
  scheduled_report  timer on the REPORT_SCHEDULE setting (UTC; Flex Consumption runs schedules on UTC), for the
                    REPORT_PERIOD setting; builds the workbook and emails it through SMTP
  send_now          POST /api/send   body {"period": "previous-month" | "month-to-date" | "YYYY-MM"} (optional;
                    default REPORT_PERIOD); builds and emails the workbook now
  report            GET/POST /api/report?period=...   JSON summary; with &format=xlsx, the workbook itself
                    (the fallback while email is not configured)
  health            GET /api/health   liveness check (no data, no key needed)

Access: send_now and report need the function key (x-functions-key header or ?code=). Email settings: report/mailer.py.
"""

import json

import azure.functions as func

from chargeback import tls
from report import endpoints

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)


def _body(req: func.HttpRequest) -> dict:
    try:
        return req.get_json() or {}
    except ValueError:
        return {}


def _http(r: endpoints.Response) -> func.HttpResponse:
    return func.HttpResponse(
        r.body, status_code=r.status, mimetype=r.mimetype, headers=r.headers
    )


def _no_bundle() -> func.HttpResponse:
    """The run stops when the CA bundle can't be created (as in DSP); the reason is in the log."""
    return func.HttpResponse(
        json.dumps(
            {
                "error": f"The custom CA bundle couldn't be created ({tls.STATUS['error']}).",
                "kind": "certificate",
            }
        ),
        status_code=500,
        mimetype="application/json",
    )


@app.timer_trigger(
    schedule="%REPORT_SCHEDULE%",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def scheduled_report(timer: func.TimerRequest) -> None:
    if tls.use_ca_bundle() is None:  # as in DSP: logged, and the run stops
        return
    endpoints.scheduled(past_due=timer.past_due)


@app.route(route="send", methods=["POST"])
def send_now(req: func.HttpRequest) -> func.HttpResponse:
    if tls.use_ca_bundle() is None:
        return _no_bundle()
    return _http(endpoints.send(dict(req.params), _body(req)))


@app.route(route="report", methods=["GET", "POST"])
def report(req: func.HttpRequest) -> func.HttpResponse:
    if tls.use_ca_bundle() is None:
        return _no_bundle()
    return _http(endpoints.report(dict(req.params), _body(req)))


@app.route(route="health", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:
    # extraCertificates: company certificates the code can see (uploaded in /var/ssl/certs, shipped in api/certs)
    body = {"status": "ok", "extraCertificates": tls.company_certificates()}
    if tls.STATUS["error"]:
        body["certificateError"] = tls.STATUS["error"]
    return func.HttpResponse(json.dumps(body), mimetype="application/json")

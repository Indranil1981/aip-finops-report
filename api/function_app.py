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

tls.trust_company_proxy()   # before any outbound call: trust Zscaler's certificate (api/certs), see chargeback/tls.py

from report import endpoints  # noqa: E402 - after the certificate set-up

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)


def _body(req: func.HttpRequest) -> dict:
    try:
        return req.get_json() or {}
    except ValueError:
        return {}


def _http(r: endpoints.Response) -> func.HttpResponse:
    return func.HttpResponse(r.body, status_code=r.status, mimetype=r.mimetype, headers=r.headers)


@app.timer_trigger(schedule="%REPORT_SCHEDULE%", arg_name="timer", run_on_startup=False, use_monitor=True)
def scheduled_report(timer: func.TimerRequest) -> None:
    endpoints.scheduled(past_due=timer.past_due)


@app.route(route="send", methods=["POST"])
def send_now(req: func.HttpRequest) -> func.HttpResponse:
    return _http(endpoints.send(dict(req.params), _body(req)))


@app.route(route="report", methods=["GET", "POST"])
def report(req: func.HttpRequest) -> func.HttpResponse:
    return _http(endpoints.report(dict(req.params), _body(req)))


@app.route(route="health", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:
    return func.HttpResponse(json.dumps({"status": "ok"}), mimetype="application/json")

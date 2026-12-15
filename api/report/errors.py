"""Failures explained for the caller: a clear message, an HTTP status, a hint on what to check, and a short kind.

The endpoints return ReportError as JSON ({"error", "kind", "hint"}); the scheduled run logs it and fails, so the
failure alert fires. Azure exceptions are recognised by class name and attributes, so this module needs no Azure
packages (and the tests can use stand-ins).
"""

from __future__ import annotations


class ReportError(Exception):
    def __init__(
        self, message: str, status: int = 500, hint: str = "", kind: str = "error"
    ):
        super().__init__(message)
        self.message, self.status, self.hint, self.kind = message, status, hint, kind

    def payload(self) -> dict:
        body = {"error": self.message, "kind": self.kind}
        if self.hint:
            body["hint"] = self.hint
        return body


def _names(exc: BaseException) -> set:
    return {c.__name__ for c in type(exc).__mro__}


NETWORK = {
    "ServiceRequestError",
    "ServiceRequestTimeoutError",
    "ServiceResponseError",
    "ServiceResponseTimeoutError",
    "ConnectionError",
    "TimeoutError",
    "gaierror",
    "IncompleteReadError",
}


def explain_storage(
    exc: BaseException, account: str, container: str, action: str
) -> ReportError:
    """Turns an exception from listing (action "list") or reading ("read") the export into a ReportError."""
    names = _names(exc)
    status = getattr(exc, "status_code", None)
    code = str(getattr(exc, "error_code", "") or "")
    where = f"container '{container}' in {account or 'the storage account'}"

    if "ResourceNotFoundError" in names or status == 404:
        if action == "read" and code != "ContainerNotFound":
            return ReportError(
                "An export file disappeared while it was being read: the export may be running (it replaces its "
                "files). Try again in a few minutes.",
                503,
                kind="export-changing",
            )
        return ReportError(
            f"The export {where} doesn't exist.",
            500,
            kind="storage-not-found",
            hint="Check EXPORTS_ACCOUNT_URL and EXPORTS_CONTAINER, and that the Cost Management export writes to "
            "this container.",
        )
    if (
        names & {"CredentialUnavailableError", "ClientAuthenticationError"}
        and status != 403
    ):
        return ReportError(
            "The Function App couldn't sign in with its managed identity to read the export.",
            500,
            kind="identity",
            hint="Check Settings > Identity on the Function App: the system-assigned identity must be On.",
        )
    if status == 403 or code.startswith("Authorization"):
        if code == "AuthorizationFailure":
            return ReportError(
                f"Azure Storage refused access to the export {where} (AuthorizationFailure): its firewall may be "
                "blocking the Function App's network.",
                500,
                kind="storage-access",
                hint="Check the storage account's networking: private endpoint approved, and the Function App's "
                "virtual network integration in place.",
            )
        return ReportError(
            f"The Function App's identity isn't allowed to read the export {where} ({code or 'HTTP 403'}).",
            500,
            kind="storage-access",
            hint="Grant the Function App's managed identity Storage Blob Data Reader on the exports container.",
        )
    if names & NETWORK:
        return ReportError(
            f"The Function App couldn't reach the storage account for the export ({type(exc).__name__}).",
            503,
            kind="storage-network",
            hint="Check the Function App's virtual network integration, and the storage account's private endpoint "
            "and DNS (privatelink.blob.core.windows.net).",
        )
    if "HttpResponseError" in names or status:
        return ReportError(
            f"Azure Storage returned an error while reading the export ({status or ''} {code}).".replace(
                "( ", "("
            ),
            502,
            kind="storage",
        )
    return ReportError(
        f"Reading the export failed ({type(exc).__name__}: {exc}).", 500, kind="storage"
    )


class ExplainingStore:
    """Wraps the export store so every storage failure arrives as an explained ReportError."""

    def __init__(self, store, account: str, container: str):
        self._store, self._account, self._container = store, account, container

    def _call(self, action, fn, *args):
        try:
            return fn(*args)
        except ReportError:
            raise
        except Exception as exc:
            raise explain_storage(exc, self._account, self._container, action) from exc

    def list(self, prefix: str = ""):
        return self._call("list", self._store.list, prefix)

    def read_bytes(self, name: str) -> bytes:
        return self._call("read", self._store.read_bytes, name)

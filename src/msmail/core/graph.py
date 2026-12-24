from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
import json
import socket
import time
from typing import Any, Callable, Mapping, Optional
from urllib import error, parse, request


from msmail.core.errors import MsmailError


GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"

DEFAULT_TIMEOUT = 30
UPLOAD_TIMEOUT = 120

# Graph throttles aggressively during batch operations. 429 and 503 mean the
# request was rejected before it was applied, so replaying it is safe for every
# verb this module uses -- including POST /send.
#
# 504 is deliberately absent: a gateway timeout is ambiguous, the backend may
# have applied the request and only lost the response. Replaying that would
# send a message twice.
RETRY_STATUS_CODES = frozenset({429, 503})
MAX_ATTEMPTS = 3
MAX_RETRY_DELAY_SECONDS = 30.0


class GraphError(MsmailError):
    pass


class RequestRejected(GraphError):
    """The request did not reach Graph or Graph explicitly rejected it."""


_manual_writes = ContextVar("manual_writes", default=False)


@contextmanager
def manual_writes():
    """Let an interactive editor control when a failed write is retried."""
    token = _manual_writes.set(True)
    try:
        yield
    finally:
        _manual_writes.reset(token)


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise GraphError("Graph redirected an authenticated request; refusing to follow it.")


def quote_path_segment(value: str) -> str:
    return parse.quote(value, safe="")


def _absolute_url(path: str, params: Optional[Mapping[str, str]] = None) -> str:
    if path.startswith("/") and not path.startswith("//"):
        url = GRAPH_BASE_URL + path
    elif path.startswith("https://"):
        url = path
    else:
        raise GraphError("Invalid Graph request URL.")
    if any(ord(char) < 33 or ord(char) == 127 for char in url):
        raise GraphError("Invalid Graph request URL.")
    if params:
        separator = "&" if "?" in url else "?"
        url = url + separator + parse.urlencode(params)
    return url


def _retry_delay(exc: error.HTTPError, attempt: int) -> float:
    retry_after = exc.headers.get("Retry-After") if exc.headers else None
    if retry_after:
        try:
            return min(float(retry_after), MAX_RETRY_DELAY_SECONDS)
        except (TypeError, ValueError):
            pass
    return min(2.0**attempt, MAX_RETRY_DELAY_SECONDS)


def _request(
    method: str,
    path: str,
    *,
    access_token: Optional[str] = None,
    params: Optional[Mapping[str, str]] = None,
    data: Optional[bytes] = None,
    headers: Optional[Mapping[str, str]] = None,
    accept: str = "application/json",
    timeout: int = DEFAULT_TIMEOUT,
    before_retry: Optional[Callable[[], None]] = None,
) -> bytes:
    url = _absolute_url(path, params)
    request_headers = {"Accept": accept}
    if access_token:
        try:
            target = parse.urlsplit(url)
        except ValueError as exc:
            raise GraphError("Invalid Graph request URL.") from exc
        if target.scheme != "https" or target.netloc.lower() != "graph.microsoft.com":
            raise GraphError("Refusing to send credentials outside Microsoft Graph.")
        request_headers["Authorization"] = f"Bearer {access_token}"
    request_headers.update(headers or {})
    open_request = request.build_opener(_NoRedirect()).open if access_token else request.urlopen

    attempts = 1 if method != "GET" and _manual_writes.get() else MAX_ATTEMPTS
    for attempt in range(attempts):
        graph_request = request.Request(
            url,
            data=data,
            headers=request_headers,
            method=method,
        )
        try:
            with open_request(graph_request, timeout=timeout) as response:
                return response.read()
        except error.HTTPError as exc:
            if exc.code in RETRY_STATUS_CODES and attempt < attempts - 1:
                time.sleep(_retry_delay(exc, attempt))
                if before_retry is not None:
                    before_retry()
                continue
            if _manual_writes.get():
                # Graph error bodies can echo fields from the submitted mail.
                exc.close()
                detail = ""
            else:
                detail = ": " + exc.read().decode("utf-8", errors="replace")
            rejected = (400 <= exc.code < 500 and exc.code != 408) or exc.code in RETRY_STATUS_CODES
            failure = RequestRejected if rejected else GraphError
            raise failure(f"Graph request failed: HTTP {exc.code} {exc.reason}{detail}") from exc
        except error.URLError as exc:
            if isinstance(exc.reason, (socket.gaierror, ConnectionRefusedError)):
                raise RequestRejected(f"Graph connection failed: {exc.reason}") from exc
            raise GraphError(f"Graph request failed: {exc}") from exc
        except Exception as exc:
            raise GraphError(f"Graph request failed: {exc}") from exc

    raise GraphError(f"Graph request failed: still throttled after {MAX_ATTEMPTS} attempts")


def _json_response(payload: bytes, *, allow_empty: bool = False) -> dict[str, Any]:
    if allow_empty and not payload:
        return {}
    try:
        return json.loads(payload.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise GraphError("Graph returned invalid JSON") from exc


def get_json(
    path: str,
    access_token: str,
    params: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    return _json_response(_request(
        "GET", path, access_token=access_token, params=params,
    ))


def get_all_pages(
    path: str,
    access_token: str,
    params: Optional[Mapping[str, str]] = None,
) -> list[dict[str, Any]]:
    """Collect `value` entries across every `@odata.nextLink` page."""
    values: list[dict[str, Any]] = []
    response = get_json(path, access_token, params=params)
    while True:
        values.extend(response.get("value") or [])
        next_link = response.get("@odata.nextLink")
        if not isinstance(next_link, str) or not next_link:
            return values
        response = get_json(next_link, access_token)


def post_json(path: str, access_token: str, body: Mapping[str, Any]) -> dict[str, Any]:
    return _json_response(
        _request(
            "POST",
            path,
            access_token=access_token,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
    )


def post_mime_json(path: str, access_token: str, mime_bytes: bytes) -> dict[str, Any]:
    return _json_response(
        _request(
            "POST",
            path,
            access_token=access_token,
            data=base64.b64encode(mime_bytes),
            headers={"Content-Type": "text/plain"},
        )
    )


def post_empty(
    path: str, access_token: str, *, before_retry: Optional[Callable[[], None]] = None,
) -> None:
    _request("POST", path, access_token=access_token, data=b"", before_retry=before_retry)


def patch_json(path: str, access_token: str, body: Mapping[str, Any]) -> None:
    _request(
        "PATCH",
        path,
        access_token=access_token,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def delete_empty(path: str, access_token: str) -> None:
    _request("DELETE", path, access_token=access_token)


def put_bytes(
    url: str,
    data: bytes,
    headers: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    # Upload-session URLs carry their own credentials; sending the Graph bearer
    # token alongside them is rejected.
    return _json_response(
        _request(
            "PUT", url, data=data,
            headers={"Content-Type": "application/octet-stream", **(headers or {})},
            timeout=UPLOAD_TIMEOUT,
        ),
        allow_empty=True,
    )


def get_bytes(
    path: str,
    access_token: str,
    accept: str = "application/octet-stream",
) -> bytes:
    return _request("GET", path, access_token=access_token, accept=accept)

"""Read-only client for the public REST API, built from its documentation (see SPEC.md, section 6)."""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import IO, Any

from basecrate import __version__

API_URL = "https://api.airtable.com"
TOKEN_VARIABLE = "AIRTABLE_TOKEN"
MIN_INTERVAL = 0.25  # the documented limit is 5 requests per second per base; this leaves a margin
MAX_RETRIES = 5
MAX_RESTARTS = 3
TIMEOUT = 60
CHUNK = 256 * 1024
RETRY_STATUSES = {500, 502, 503, 504}
NETWORK_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError)


class BasecrateError(Exception):
    """An error with a message meant for the user."""


class ApiError(BasecrateError):
    def __init__(self, message: str, status: int | None = None, kind: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind


class DownloadError(BasecrateError):
    """An attachment could not be downloaded. `refused` means the link itself was turned down."""

    def __init__(self, message: str, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused


def read_token() -> str:
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not token:
        raise BasecrateError(
            f"{TOKEN_VARIABLE} is not set. Create a personal access token with the scopes "
            "data.records:read and schema.bases:read, then set it in the environment."
        )
    # http.client would print an invalid header value, token included, in its own error.
    if not (token.isascii() and token.isprintable()) or " " in token:
        raise BasecrateError(f"{TOKEN_VARIABLE} contains characters that cannot be in a token.")
    return token


def is_safe_url(url: str) -> bool:
    """HTTPS, or HTTP to this machine."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme == "https":
        return bool(host)
    if parts.scheme != "http":
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib repeats the Authorization header on redirects, so API redirects are not followed."""

    def redirect_request(
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        if not is_safe_url(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _error_details(error: urllib.error.HTTPError) -> tuple[str, str]:
    """The documented bodies are {"error": "TYPE"} and {"error": {"type": ..., "message": ...}}."""
    try:
        body = json.loads(error.read(64 * 1024))
        detail = body["error"]
    except (ValueError, KeyError, TypeError, OSError, http.client.HTTPException):
        return "", ""
    if isinstance(detail, dict):
        return str(detail.get("type", "")), str(detail.get("message", ""))
    return str(detail), ""


def _retry_after(headers: Message) -> float:
    try:
        return max(0.0, float(headers.get("Retry-After", "0")))
    except ValueError:
        return 0.0


def _quote(part: str) -> str:
    return urllib.parse.quote(part, safe="")


@dataclass
class Client:
    token: str = field(repr=False)
    api_url: str = API_URL
    retry_wait: float = 30.0
    log: Callable[[str], None] = lambda message: None
    sleep: Callable[[float], None] = time.sleep
    calls: int = 0

    def __post_init__(self) -> None:
        self.api_url = self.api_url.rstrip("/")
        if not is_safe_url(self.api_url):
            raise BasecrateError("--api-url must be an https:// URL, or http:// on this machine.")
        self._api = urllib.request.build_opener(_NoRedirect)
        self._files = urllib.request.build_opener(_SafeRedirect)
        self._lock = threading.Lock()
        self._next_request = 0.0

    # -- endpoints ---------------------------------------------------------------------------

    def bases(self) -> list[dict[str, Any]]:
        return self._pages("/v0/meta/bases", "bases", {})

    def tables(self, base_id: str) -> list[dict[str, Any]]:
        payload = self._get(f"/v0/meta/bases/{_quote(base_id)}/tables", {})
        return _objects(payload, "tables")

    def records(self, base_id: str, table_id: str) -> list[dict[str, Any]]:
        path = f"/v0/{_quote(base_id)}/{_quote(table_id)}"
        params = {"pageSize": "100", "returnFieldsByFieldId": "true"}
        for attempt in range(MAX_RESTARTS + 1):
            try:
                return self._pages(path, "records", params)
            except ApiError as error:
                # The cursor expires when the client is idle or a server restarts. The
                # documentation says to start again from the beginning.
                if error.kind != "LIST_RECORDS_ITERATOR_NOT_AVAILABLE" or attempt == MAX_RESTARTS:
                    raise
                self.log("The listing expired on the server, reading this table again")
        raise AssertionError("unreachable")

    def record(self, base_id: str, table_id: str, record_id: str) -> dict[str, Any]:
        path = f"/v0/{_quote(base_id)}/{_quote(table_id)}/{_quote(record_id)}"
        return self._get(path, {"returnFieldsByFieldId": "true"})

    def download(self, url: str, target: Path, size: int | None) -> tuple[int, str]:
        """Save an attachment link to `target`. Returns its size and SHA-256.

        The link carries its own permission, so the token is not sent.
        """
        if not is_safe_url(url):
            raise DownloadError("the link is not an https:// URL")
        request = urllib.request.Request(url, headers={"User-Agent": f"basecrate/{__version__}"})
        partial = target.with_name(target.name + ".part")
        for attempt in range(MAX_RETRIES + 1):
            try:
                written, digest, announced = self._save(request, partial)
            except urllib.error.HTTPError as error:
                error.close()
                if error.code != 429 and error.code not in RETRY_STATUSES:
                    raise DownloadError(f"HTTP {error.code}", refused=error.code < 500) from None
                reason = f"HTTP {error.code}"
            except NETWORK_ERRORS as error:
                if isinstance(error, OSError) and error.filename is not None:
                    raise  # a problem with the local file, not with the network
                reason = _reason(error)
            else:
                expected = announced if announced is not None else size
                if expected is None or written == expected:
                    os.replace(partial, target)
                    return written, digest
                reason = f"got {written} of {expected} bytes"
            partial.unlink(missing_ok=True)
            if attempt < MAX_RETRIES:
                self.sleep(min(2.0**attempt, self.retry_wait))
        raise DownloadError(reason)

    # -- transport ---------------------------------------------------------------------------

    def _save(self, request: urllib.request.Request, path: Path) -> tuple[int, str, int | None]:
        digest = hashlib.sha256()
        written = 0
        with self._files.open(request, timeout=TIMEOUT) as response, path.open("wb") as file:
            length = response.headers.get("Content-Length", "")
            while chunk := response.read(CHUNK):
                file.write(chunk)
                digest.update(chunk)
                written += len(chunk)
        return written, digest.hexdigest(), int(length) if length.isdigit() else None

    def _pages(self, path: str, key: str, params: dict[str, str]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        query = dict(params)
        while True:
            payload = self._get(path, query)
            items.extend(_objects(payload, key))
            offset = payload.get("offset")
            if not offset:
                return items
            if offset in seen:
                raise ApiError("The API returned the same page cursor twice, so the listing cannot end.")
            seen.add(offset)
            query["offset"] = str(offset)

    def _throttle(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next_request)
            self._next_request = start + MIN_INTERVAL
            self.calls += 1
        if start > now:
            self.sleep(start - now)

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        url = self.api_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {self.token}", "User-Agent": f"basecrate/{__version__}"},
        )
        for attempt in range(MAX_RETRIES + 1):
            self._throttle()
            last = attempt == MAX_RETRIES
            try:
                with self._api.open(request, timeout=TIMEOUT) as response:
                    payload = _parse(response.read())
            except urllib.error.HTTPError as error:
                with error:
                    if error.code == 429 and not last:
                        wait = max(self.retry_wait, _retry_after(error.headers))
                        self.log(f"Rate limited (429), waiting {wait:g} s")
                    elif error.code in RETRY_STATUSES and not last:
                        wait = min(2.0**attempt, self.retry_wait)
                        self.log(f"The API answered {error.code}, trying again in {wait:g} s")
                    else:
                        raise _api_error(error) from None
            except ValueError:
                raise ApiError("The API sent a response that is not JSON.") from None
            except NETWORK_ERRORS as error:
                if last:
                    raise ApiError(f"Cannot reach the API: {_reason(error)}") from None
                wait = min(2.0**attempt, self.retry_wait)
                self.log(f"Network error ({_reason(error)}), trying again in {wait:g} s")
            else:
                if not isinstance(payload, dict):
                    raise ApiError("The API sent a response of an unexpected shape.")
                return payload
            self.sleep(wait)
        raise AssertionError("unreachable")


def _parse(body: bytes) -> Any:
    payload = json.loads(body)
    if b"\\ud" in body.lower():
        # Half of an emoji, cut by a length limit, is valid JSON but cannot be written as UTF-8.
        payload = json.loads(json.dumps(payload, ensure_ascii=False).encode("utf-8", "replace"))
    return payload


def _reason(error: BaseException) -> str:
    reason = getattr(error, "reason", None) or error
    return str(reason) or type(error).__name__


def _objects(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
    items = payload.get(key)
    if not isinstance(items, list) or not all(
        isinstance(item, dict) and isinstance(item.get("id"), str) for item in items
    ):
        raise ApiError(f"The API sent a response without a valid '{key}' list.")
    return items


def _api_error(error: urllib.error.HTTPError) -> ApiError:
    kind, message = _error_details(error)
    hints = {
        401: f"The token was not accepted. Check {TOKEN_VARIABLE}.",
        403: "Access denied. The token needs the scopes data.records:read and schema.bases:read, "
        "and access to this base.",
        404: "Not found. Check the base id, and that the token has access to this base.",
        429: "Still rate limited after several tries. Another program may be using the same base, "
        "or the workspace has used its monthly API calls.",
    }
    text = hints.get(error.code, f"The API answered HTTP {error.code}.")
    if 300 <= error.code < 400:
        text = f"The API answered with a redirect (HTTP {error.code}), which is not followed."
    detail = ": ".join(part for part in (kind, message) if part)
    return ApiError(f"{text} ({detail})" if detail else text, error.code, kind)

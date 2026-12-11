from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        if not self.body:
            return {}
        return json.loads(self.body.decode("utf-8"))


class ApiError(RuntimeError):
    def __init__(
        self,
        status_code: int,
        message: str,
        url: str = "",
        body_text: str = "",
    ) -> None:
        self.status_code = status_code
        self.url = url
        self.body_text = body_text
        super().__init__(message)


TransportFn = Callable[[str, str, dict[str, str], Optional[bytes], float], HttpResponse]


def _default_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: Optional[bytes],
    timeout: float,
) -> HttpResponse:
    req = urllib.request.Request(url=url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponse(status=resp.status, headers=resp_headers, body=resp.read())
    except urllib.error.HTTPError as exc:
        err_body = exc.read() if exc.fp is not None else b""
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return HttpResponse(status=exc.code, headers=resp_headers, body=err_body)


class HttpClient:
    RETRYABLE_STATUSES: frozenset[int] = frozenset({429, 500, 502, 503, 504})

    def __init__(
        self,
        transport: Optional[TransportFn] = None,
        max_retries: int = 4,
        base_backoff_seconds: float = 0.75,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._transport = transport or _default_transport
        self._max_retries = max_retries
        self._base_backoff = base_backoff_seconds
        self._sleep = sleep_fn

    def request(
        self,
        method: str,
        url: str,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[Any] = None,
        form_body: Optional[dict[str, str]] = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        full_url = self._build_url(url, params)
        req_headers = dict(headers or {})
        body_bytes: Optional[bytes] = None

        if json_body is not None:
            body_bytes = json.dumps(json_body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
            req_headers.setdefault("Accept", "application/json")
        elif form_body is not None:
            body_bytes = urllib.parse.urlencode(form_body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
            req_headers.setdefault("Accept", "application/json")

        attempt = 0
        while True:
            try:
                response = self._transport(method.upper(), full_url, req_headers, body_bytes, timeout)
            except urllib.error.URLError as exc:
                if attempt >= self._max_retries:
                    raise ApiError(0, f"Network error calling {full_url}: {exc.reason}", url=full_url) from exc
                self._sleep(self._backoff_delay(attempt, None))
                attempt += 1
                continue

            if response.status in self.RETRYABLE_STATUSES and attempt < self._max_retries:
                retry_after = response.headers.get("retry-after")
                self._sleep(self._backoff_delay(attempt, retry_after))
                attempt += 1
                continue

            if response.status >= 400:
                body_text = response.body.decode("utf-8", errors="replace")
                detail = self._extract_error_message(body_text, response.status)
                raise ApiError(
                    status_code=response.status,
                    message=f"HTTP {response.status} for {method.upper()} {full_url}: {detail}",
                    url=full_url,
                    body_text=body_text,
                )

            return response

    def request_json(
        self,
        method: str,
        url: str,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[Any] = None,
        form_body: Optional[dict[str, str]] = None,
        timeout: float = 30.0,
    ) -> Any:
        merged_headers = {"Accept": "application/json"}
        if headers:
            merged_headers.update(headers)
        response = self.request(
            method=method,
            url=url,
            headers=merged_headers,
            params=params,
            json_body=json_body,
            form_body=form_body,
            timeout=timeout,
        )
        return response.json()

    def request_bytes(
        self,
        method: str,
        url: str,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict[str, Any]] = None,
        timeout: float = 60.0,
    ) -> bytes:
        response = self.request(
            method=method,
            url=url,
            headers=headers,
            params=params,
            timeout=timeout,
        )
        return response.body

    @staticmethod
    def _build_url(url: str, params: Optional[dict[str, Any]]) -> str:
        if not params:
            return url
        filtered = [(k, str(v)) for k, v in params.items() if v is not None]
        if not filtered:
            return url
        query = urllib.parse.urlencode(filtered, quote_via=urllib.parse.quote)
        sep = "&" if "?" in url else "?"
        return f"{url}{sep}{query}"

    def _backoff_delay(self, attempt: int, retry_after: Optional[str]) -> float:
        if retry_after:
            try:
                parsed = float(retry_after)
                if parsed > 0:
                    return min(parsed, 60.0)
            except ValueError:
                pass
        base_delay = min(self._base_backoff * (2 ** attempt), 30.0)
        return base_delay * random.uniform(0.75, 1.25)

    @staticmethod
    def _extract_error_message(body_text: str, status: int) -> str:
        try:
            payload = json.loads(body_text)
        except Exception:
            return body_text[:400] or f"HTTP {status}"
        if isinstance(payload, dict):
            if "error_description" in payload:
                err = payload.get("error", "")
                desc = payload.get("error_description", "")
                return f"{err}: {desc}".strip(": ")
            err_obj = payload.get("error")
            if isinstance(err_obj, dict):
                return str(err_obj.get("message") or err_obj)
            if err_obj:
                return str(err_obj)
        return body_text[:400] or f"HTTP {status}"

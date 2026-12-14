"""Allowlisted HTTP endpoints and a POST-capable transport for the derivatives downloader.

Only the endpoints in ``ENDPOINTS`` can be requested: method, base URL, query/body keys and
value formats are all checked, before any network call.
"""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit

USER_AGENT = "Mozilla/5.0"
FORM_TYPE = "application/x-www-form-urlencoded"

_DAY_SLASH = r"\d{4}/\d{2}/\d{2}"
_DAY_COMPACT = r"\d{8}"
_ROC_MONTH = r"\d{3}\d{2}"


class AllowlistError(ValueError):
    """The request is not in the allowlist."""


class TransportError(Exception):
    """A retryable transport failure; only the exception class name is kept."""


@dataclass(frozen=True)
class Endpoint:
    name: str
    host: str
    source: str  # short name of the raw store directory
    method: str
    base: str
    keys: tuple[tuple[str, str], ...]  # (key, value pattern), in encoding order
    optional: frozenset[str] = frozenset()

    @property
    def key_names(self) -> tuple[str, ...]:
        return tuple(k for k, _ in self.keys)


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    body: bytes | None = None

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes


Transport = Callable[[HttpRequest, float, int], Response]


def _endpoint(
    name: str,
    host: str,
    source: str,
    method: str,
    path: str,
    keys: tuple[tuple[str, str], ...],
    optional: tuple[str, ...] = (),
) -> Endpoint:
    return Endpoint(name, host, source, method, f"https://{host}{path}", keys, frozenset(optional))


_MOPS_PATH = "/mops/web/ajax_t90sb01"
_MOPS_HEAD = (("encodeURIComponent", "1"), ("step", "1"))
_MOPS_R = ("r", "[12]")

ENDPOINTS: dict[str, Endpoint] = {
    e.name: e
    for e in (
        _endpoint(
            "taifex_fut_range",
            "www.taifex.com.tw",
            "taifex",
            "POST",
            "/cht/3/futDataDown",
            (
                ("down_type", "1"),
                ("commodity_id", "all"),
                ("commodity_id2", ""),
                ("queryStartDate", _DAY_SLASH),
                ("queryEndDate", _DAY_SLASH),
            ),
        ),
        _endpoint(
            "taifex_fut_year",
            "www.taifex.com.tw",
            "taifex",
            "POST",
            "/cht/3/futDataDown",
            (("down_type", "2"), ("his_year", r"\d{4}")),
        ),
        _endpoint(
            "taifex_large_trader",
            "www.taifex.com.tw",
            "taifex",
            "POST",
            "/cht/3/largeTraderFutDown",
            (("queryStartDate", _DAY_SLASH), ("queryEndDate", _DAY_SLASH)),
        ),
        _endpoint(
            "taifex_adjust",
            "www.taifex.com.tw",
            "taifex",
            "POST",
            "/cht/11/adjustContract",
            (("query_year", r"\d{4}"),),
        ),
        _endpoint(
            "twse_quotes",
            "www.twse.com.tw",
            "twse",
            "GET",
            "/rwd/zh/afterTrading/MI_INDEX",
            (("date", _DAY_COMPACT), ("type", "ALL"), ("response", "json")),
        ),
        _endpoint(
            "tpex_quotes",
            "www.tpex.org.tw",
            "tpex",
            "GET",
            "/www/zh-tw/afterTrading/dailyQuotes",
            (("date", _DAY_SLASH), ("id", "EW"), ("response", "json")),
        ),
        _endpoint(
            "twse_oddlot",
            "www.twse.com.tw",
            "twse",
            "GET",
            "/rwd/zh/afterTrading/TWTC7U",
            (("date", _DAY_COMPACT), ("response", "json")),
        ),
        _endpoint(
            "tpex_oddlot",
            "www.tpex.org.tw",
            "tpex",
            "GET",
            "/www/zh-tw/afterTrading/oddQuote",
            (("date", _DAY_SLASH), ("response", "json")),
        ),
        _endpoint(
            "mops_expired",
            "mopsov.twse.com.tw",
            "mops",
            "POST",
            _MOPS_PATH,
            (
                *_MOPS_HEAD,
                ("firstin", "ture"),
                ("off", "1"),
                _MOPS_R,
                ("rc", "0"),
                ("start_date", _ROC_MONTH),
                ("end_date", _ROC_MONTH),
            ),
        ),
        _endpoint(
            "mops_listed",
            "mopsov.twse.com.tw",
            "mops",
            "POST",
            _MOPS_PATH,
            (*_MOPS_HEAD, ("firstin", "ture"), ("off", "1"), _MOPS_R, ("rc", "1")),
        ),
        _endpoint(
            "mops_page",
            "mopsov.twse.com.tw",
            "mops",
            "POST",
            _MOPS_PATH,
            (
                *_MOPS_HEAD,
                ("firstin", "1"),
                ("off", "1"),
                ("isShowForm", "1"),
                _MOPS_R,
                ("rc", "[01]"),
                ("start_date", _ROC_MONTH),
                ("end_date", _ROC_MONTH),
                ("pageno", r"[2-9]|[1-9]\d{1,2}"),
                ("pagesize", ""),
            ),
            optional=("start_date", "end_date"),
        ),
    )
}

# Pacing between request starts, per host (seconds).
INTERVALS: dict[str, float] = {
    "www.taifex.com.tw": 4.0,
    "www.twse.com.tw": 4.0,
    "www.tpex.org.tw": 4.0,
    "mopsov.twse.com.tw": 6.0,
}


def allowlist_table() -> list[tuple[str, str, str, str]]:
    """``(name, method, base URL, keys)`` rows of the allowlist."""
    return [(e.name, e.method, e.base, "&".join(e.key_names)) for e in ENDPOINTS.values()]


def _validate(endpoint: Endpoint, params: Mapping[str, str]) -> None:
    allowed = dict(endpoint.keys)
    unknown = set(params) - set(allowed)
    if unknown:
        raise AllowlistError(f"{endpoint.name}: parameter not allowed")
    for key, pattern in allowed.items():
        if key not in params:
            if key in endpoint.optional:
                continue
            raise AllowlistError(f"{endpoint.name}: parameter {key} is required")
        if not re.fullmatch(pattern, params[key]):
            raise AllowlistError(f"{endpoint.name}: invalid value for {key}")
    if endpoint.name == "mops_page" and ("start_date" in params) != ("end_date" in params):
        raise AllowlistError("mops_page: start_date and end_date go together")
    if endpoint.name == "mops_page" and ("start_date" in params) != (params["rc"] == "0"):
        raise AllowlistError("mops_page: date range only with rc=0")


def _encode(endpoint: Endpoint, params: Mapping[str, str]) -> str:
    return urlencode([(k, params[k]) for k, _ in endpoint.keys if k in params], safe="/")


def build_request(name: str, params: Mapping[str, str]) -> HttpRequest:
    """Build the request of an allowlisted endpoint; anything else raises ``AllowlistError``."""
    endpoint = ENDPOINTS.get(name)
    if endpoint is None:
        raise AllowlistError("endpoint is not allowlisted")
    _validate(endpoint, params)
    encoded = _encode(endpoint, params)
    if endpoint.method == "GET":
        return HttpRequest("GET", f"{endpoint.base}?{encoded}")
    return HttpRequest("POST", endpoint.base, encoded.encode("ascii"))


def check_request(request: HttpRequest) -> Endpoint:
    """Verify an arbitrary request against the allowlist and return its endpoint."""
    parts = urlsplit(request.url)
    base = f"{parts.scheme}://{parts.netloc}{parts.path}"
    if parts.fragment or parts.username or parts.password:
        raise AllowlistError("request URL is not allowlisted")
    raw = (
        parts.query if request.method == "GET" else (request.body or b"").decode("ascii", "replace")
    )
    if request.method == "GET" and request.body:
        raise AllowlistError("GET request with a body")
    if request.method == "POST" and parts.query:
        raise AllowlistError("POST request with a query string")
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=bool(raw))
    except ValueError:
        raise AllowlistError("malformed query or body") from None
    params = dict(pairs)
    if len(params) != len(pairs):
        raise AllowlistError("repeated parameter")
    candidates = [e for e in ENDPOINTS.values() if e.method == request.method and e.base == base]
    if not candidates:
        raise AllowlistError("request URL is not allowlisted")
    for endpoint in candidates:
        try:
            _validate(endpoint, params)
        except AllowlistError:
            continue
        if _encode(endpoint, params) == raw:
            return endpoint
    raise AllowlistError("request parameters are not allowlisted")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: object, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        return None


def urllib_transport(request: HttpRequest, timeout: float, max_bytes: int) -> Response:
    """Perform an allowlisted request; redirects are not followed (3xx is returned as is)."""
    check_request(request)
    headers = {"User-Agent": USER_AGENT}
    if request.method == "POST":
        headers["Content-Type"] = FORM_TYPE
    req = urllib.request.Request(
        request.url, data=request.body, headers=headers, method=request.method
    )
    opener = urllib.request.build_opener(_NoRedirect)
    started = time.monotonic()
    try:
        response = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    except Exception as exc:
        raise TransportError(type(exc).__name__) from None
    chunks: list[bytes] = []
    size = 0
    try:
        while True:
            if time.monotonic() - started > timeout:
                raise TransportError("DeadlineExceeded")
            try:
                chunk = response.read(min(65536, max_bytes + 1 - size))
            except Exception as exc:
                raise TransportError(type(exc).__name__) from None
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > max_bytes:
                raise TransportError("ResponseTooLarge")
        return Response(int(response.status), b"".join(chunks))
    finally:
        response.close()

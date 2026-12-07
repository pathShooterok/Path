import http.client
import ipaddress
import random
import socket
import threading
import time
from contextvars import ContextVar, copy_context
from functools import wraps
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from core import cache
from core.config import get_config
from core.text import strip_controls

RETRY_STATUS_CODES = {429, 502, 503, 504}
CHUNK_SIZE = 64 * 1024
NON_PUBLIC_ERROR = "Requests to non-public IP addresses are not allowed"
DEADLINE_ERROR = "Maximum scan time reached"

class RunBudget:
    def __init__(self, max_requests: int, max_bytes: int, seconds: int):
        self.lock = threading.Lock()
        self.max_requests = max_requests
        self.max_bytes = max_bytes
        self.deadline = time.monotonic() + seconds
        self.requests = 0
        self.used_bytes = 0


_current_budget: ContextVar[RunBudget | None] = ContextVar("path_run_budget", default=None)


def request_budget(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        cfg = get_config()["http"]
        budget = RunBudget(
            max(1, int(cfg.get("max_requests_per_run", 100))),
            max(1, int(cfg.get("max_total_response_bytes", 20 * 1024 * 1024))),
            max(1, int(cfg.get("max_run_seconds", 120))),
        )
        token = _current_budget.set(budget)

        try:
            return function(*args, **kwargs)
        finally:
            _current_budget.reset(token)

            with budget.lock:
                requests = budget.requests
                used_bytes = budget.used_bytes

            print(
                f"[*] Network budget used: {requests}/{budget.max_requests} requests, "
                f"{used_bytes}/{budget.max_bytes} response bytes"
            )

    return wrapped


def bind_context(function):
    context = copy_context()

    def run(*args, **kwargs):
        return context.run(function, *args, **kwargs)

    return run


def _take_request_slot() -> str | None:
    budget = _current_budget.get()

    if budget is None:
        return None

    with budget.lock:
        if time.monotonic() >= budget.deadline:
            return DEADLINE_ERROR

        if budget.requests >= budget.max_requests:
            return "Maximum HTTP requests per scan reached"

        budget.requests += 1

    return None


def _request_timeout(timeout: float) -> float:
    budget = _current_budget.get()

    if budget is None:
        return timeout

    return min(timeout, max(0.001, budget.deadline - time.monotonic()))


def _deadline_passed() -> bool:
    budget = _current_budget.get()

    return budget is not None and time.monotonic() >= budget.deadline


def _sleep(seconds: float) -> None:
    budget = _current_budget.get()

    if budget is not None:
        seconds = min(seconds, max(0.0, budget.deadline - time.monotonic()))

    if seconds > 0:
        time.sleep(seconds)


def _reserve_response_bytes(limit: int) -> int:
    budget = _current_budget.get()

    if budget is None:
        return limit

    with budget.lock:
        remaining = budget.max_bytes - budget.used_bytes

        if remaining <= 0:
            return 0

        reserved = min(limit, remaining)
        budget.used_bytes += reserved

        return reserved


def _release_response_bytes(reserved: int, used: int = 0) -> None:
    budget = _current_budget.get()

    if budget is None:
        return

    with budget.lock:
        budget.used_bytes -= max(0, reserved - used)


def _resolve_public(host: str, port: int) -> tuple[list, str | None]:
    host = host.rstrip(".")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        addresses = [literal]
    else:
        try:
            ascii_host = host.encode("idna").decode("ascii")
            addresses = [
                ipaddress.ip_address(item[4][0])
                for item in socket.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM)
            ]
        except (UnicodeError, OSError, ValueError):
            return [], "Could not resolve URL hostname"

    if not addresses or any(not address.is_global for address in addresses):
        return [], NON_PUBLIC_ERROR
    return addresses, None


def _validate_public_url(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in ("http", "https"):
            return "Only http:// and https:// URLs are supported"
        if not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return "URL must have a hostname and must not include credentials"
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError:
        return "Invalid URL"

    _, error = _resolve_public(parsed.hostname, port)
    return error


def _pinned_connection(address, *args, **kwargs):
    host, port = address
    addresses, error = _resolve_public(host, port)
    if error:
        raise OSError(error)
    last_error = None
    for ip in addresses:
        try:
            return socket.create_connection((str(ip), port), *args, **kwargs)
        except OSError as exc:
            last_error = exc
    raise last_error


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _pinned_connection


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _pinned_connection


def _via_proxy(req) -> bool:
    return req.has_proxy() or bool(getattr(req, "_tunnel_host", None))


class _SafeHTTPHandler(HTTPHandler):
    def http_open(self, req):
        connection = http.client.HTTPConnection if _via_proxy(req) else _PinnedHTTPConnection
        return self.do_open(connection, req)


class _SafeHTTPSHandler(HTTPSHandler):
    def https_open(self, req):
        connection = http.client.HTTPSConnection if _via_proxy(req) else _PinnedHTTPSConnection
        extra = {}
        if hasattr(self, "_check_hostname"):
            extra["check_hostname"] = self._check_hostname
        return self.do_open(connection, req, context=self._context, **extra)


class _SafeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        error = _validate_public_url(newurl)
        if error:
            raise URLError(error)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _headers(extra: dict | None = None) -> dict:
    cfg = get_config()["http"]
    headers = {
        "User-Agent": random.choice(cfg["user_agents"]),
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": cfg["accept_language"],
    }
    if extra:
        headers.update(extra)
    return headers


def _read_body(response, limit: int) -> tuple[bytes, bool]:
    chunks, size = [], 0
    while size <= limit:
        if _deadline_passed():
            return b"".join(chunks), True
        chunk = response.read1(min(CHUNK_SIZE, limit + 1 - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks), False


def _close(error: HTTPError) -> None:
    try:
        error.close()
    except Exception:
        pass


def fetch(url: str, headers: dict | None = None, timeout: float | None = None) -> dict:
    cfg = get_config()["http"]
    timeout = timeout or cfg["timeout"]
    max_bytes = cfg["max_response_bytes"]
    retries = cfg["retries"]
    backoff = cfg["backoff"]

    result = {
        "ok": False, "status": None, "final_url": url,
        "headers": {}, "data": b"", "truncated": False, "error": None,
    }

    error = _validate_public_url(url)
    if error:
        result["error"] = error
        return result

    cached = cache.load(url, headers)
    if cached is not None:
        return cached

    request = Request(url, headers=_headers(headers))
    opener = build_opener(_SafeRedirectHandler(), _SafeHTTPHandler(), _SafeHTTPSHandler())

    for attempt in range(retries + 1):
        byte_limit = _reserve_response_bytes(max_bytes)
        if not byte_limit:
            result["error"] = "Maximum response bytes per scan reached"
            return result
        error = _take_request_slot()
        if error:
            _release_response_bytes(byte_limit)
            result["error"] = error
            return result
        try:
            with opener.open(request, timeout=_request_timeout(timeout)) as response:
                data, deadline_reached = _read_body(response, byte_limit)
                status = response.status
                final_url = strip_controls(response.geturl())
                response_headers = response.headers
        except HTTPError as e:
            _release_response_bytes(byte_limit)
            retry_after = e.headers.get("Retry-After") if e.headers else None
            _close(e)
            result["status"] = e.code
            result["error"] = strip_controls(f"HTTP {e.code}: {e.reason}")
            if e.code in RETRY_STATUS_CODES and attempt < retries:
                wait = int(retry_after) if retry_after and retry_after.isdigit() \
                    else backoff * (2 ** attempt)
                _sleep(min(wait, 30))
                continue
            return result
        except (URLError, TimeoutError) as e:
            _release_response_bytes(byte_limit)
            result["error"] = strip_controls(str(getattr(e, "reason", e)))
            if attempt < retries:
                _sleep(backoff * (2 ** attempt))
                continue
            return result
        except Exception as e:
            _release_response_bytes(byte_limit)
            result["error"] = strip_controls(str(e))
            return result

        truncated = len(data) > byte_limit
        data = data[:byte_limit]
        _release_response_bytes(byte_limit, len(data))
        if deadline_reached:
            result["error"] = DEADLINE_ERROR
            return result

        result.update(
            ok=True,
            status=status,
            final_url=final_url,
            headers=response_headers,
            truncated=truncated,
            data=data,
            error=None,
        )
        try:
            cache.store(url, headers, result)
        except Exception:
            pass
        return result

    return result


def decode_body(result: dict) -> str:
    data = result.get("data") or b""
    charset = None
    headers = result.get("headers")
    if headers is not None and hasattr(headers, "get_content_charset"):
        charset = headers.get_content_charset()
    try:
        return data.decode(charset or "utf-8", errors="ignore")
    except LookupError:
        return data.decode("utf-8", errors="ignore")

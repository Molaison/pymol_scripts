"""Dependency-free HTTP/HTTPS keep-alive client and multi-endpoint pool for Studio's PyMOL API."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import gzip
import http.client
import io
import json
import re
import select
import socket
import ssl
import threading
import time
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit
import zlib

MAX_RESPONSE_BYTES = 128 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
_CHUNK_SIZE = 64 * 1024
_DEFAULT_POOL_SIZE = 6
_DEFAULT_IDLE_TIMEOUT = 60.0
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_SAFE_RETRY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_STALE_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    BrokenPipeError,
    ConnectionResetError,
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\bAuthorization([\"']?\s*[:=]\s*[\"']?)(?:(?:Bearer|Basic|Token)\s+)?[^\s,;\"'<>]+"
)
_BEARER_TOKEN_RE = re.compile(r"(?i)\bBearer\s+[^\s,;\"'<>]+")
_KV_TOKEN_RE = re.compile(
    r"(?i)\b((?:access_|refresh_|auth_|id_)?token|api[._-]?key|apikey|client_?secret|secret|password|passwd|private[._-]?key|access[._-]?key|set[-_]?cookie|session_?cookie|cookie|credentials?)([\"']?\s*[:=]\s*[\"']?)[^\s&;,\"'<>]+"
)
_SECRET_KEY_TOKENS = frozenset({
    "token",
    "tokens",
    "secret",
    "secrets",
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "authorization",
    "auth",
    "cookie",
    "cookies",
    "apikey",
    "credential",
    "credentials",
    "bearer",
    "jwt",
})
_SECRET_KEY_FRAGMENTS = (
    "token",
    "access_token",
    "refresh_token",
    "auth_token",
    "id_token",
    "api_key",
    "apikey",
    "secret",
    "secret_key",
    "client_secret",
    "password",
    "passwd",
    "authorization",
    "auth_header",
    "cookie",
    "set_cookie",
    "session_cookie",
    "credential",
    "credentials",
    "private_key",
    "access_key",
    "bearer",
    "jwt",
)
_SECRET_KEY_COLLAPSED = tuple(
    dict.fromkeys(frag.replace("_", "") for frag in _SECRET_KEY_FRAGMENTS)
)
_MAX_SANITIZE_DEPTH = 32


def _normalize_url(url: str) -> str:
    return url.strip().rstrip("/")


def _normalize_extra_tokens(extra_tokens: Iterable[str]) -> tuple[str, ...]:
    if not extra_tokens:
        return ()
    if isinstance(extra_tokens, str):
        raw_tokens = [extra_tokens]
    else:
        raw_tokens = [str(tok) for tok in extra_tokens if tok is not None]
    filtered = {tok.strip() for tok in raw_tokens if tok and tok.strip()}
    return tuple(sorted(filtered, key=len, reverse=True))


def _normalize_key(key: Any) -> str:
    raw = str(key or "").strip()
    if not raw:
        return ""
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw).lower()
    return re.sub(r"[^a-z0-9]+", "_", snake).strip("_")


def _is_secret_key(key: Any) -> bool:
    norm = _normalize_key(key)
    if not norm:
        return False
    parts = norm.split("_")
    if any(part in _SECRET_KEY_TOKENS for part in parts):
        return True
    if any(frag in norm for frag in _SECRET_KEY_FRAGMENTS):
        return True
    collapsed = norm.replace("_", "")
    return any(frag in collapsed for frag in _SECRET_KEY_COLLAPSED)


def redact_secrets(text: str, extra_tokens: Iterable[str] = ()) -> str:
    """Redact Bearer/Authorization/token secrets and any known non-empty token literals from text."""
    if text is None:
        return ""
    result = str(text)
    if not result:
        return ""
    tokens = _normalize_extra_tokens(extra_tokens)
    if tokens:
        pattern = "|".join(re.escape(tok) for tok in tokens)
        result = re.sub(pattern, "[REDACTED]", result)
    result = _AUTH_HEADER_RE.sub(r"Authorization\1[REDACTED]", result)
    result = _BEARER_TOKEN_RE.sub("Bearer [REDACTED]", result)
    result = _KV_TOKEN_RE.sub(r"\1\2[REDACTED]", result)
    return result


def _sanitize_value(obj: Any, tokens: tuple[str, ...], depth: int) -> Any:
    if depth > _MAX_SANITIZE_DEPTH:
        return "[TRUNCATED]"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return redact_secrets(obj, extra_tokens=tokens)
    if isinstance(obj, dict):
        cleaned: dict[Any, Any] = {}
        for key, val in obj.items():
            if _is_secret_key(key):
                continue
            safe_key = redact_secrets(key, extra_tokens=tokens) if isinstance(key, str) else key
            cleaned[safe_key] = _sanitize_value(val, tokens, depth + 1)
        return cleaned
    if isinstance(obj, list):
        return [_sanitize_value(item, tokens, depth + 1) for item in obj]
    if isinstance(obj, tuple):
        return tuple(_sanitize_value(item, tokens, depth + 1) for item in obj)
    return redact_secrets(str(obj), extra_tokens=tokens)


def sanitize_payload(obj: Any, extra_tokens: Iterable[str] = ()) -> Any:
    """Recursively drop secret-like dict entries and redact secrets in all strings."""
    tokens = _normalize_extra_tokens(extra_tokens)
    return _sanitize_value(obj, tokens, 0)


class ApiError(RuntimeError):
    def __init__(self, message, status=None, detail=None):
        super().__init__(message)
        self.status = status
        self.detail = detail


def _close_quietly(conn: Optional[http.client.HTTPConnection]) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


def _is_connection_alive(conn: http.client.HTTPConnection) -> bool:
    sock = getattr(conn, "sock", None)
    if sock is None:
        return False
    try:
        pending = getattr(sock, "pending", None)
        if callable(pending) and pending() > 0:
            return False
        fd = sock.fileno()
        if fd < 0:
            return False
        readable, _, errored = select.select([sock], [], [sock], 0)
        return not readable and not errored
    except (OSError, ValueError):
        return False


def _remaining_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0.0:
        raise TimeoutError("请求超时")
    return remaining


class _DeadlineRawIO(io.RawIOBase):
    """RawIOBase adapter refreshing socket timeout before every low-level recv."""

    def __init__(self, raw: Any, sock: Any, deadline: float):
        self._raw = raw
        self._sock = sock
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        rem = _remaining_timeout(self._deadline)
        if self._sock is not None:
            self._sock.settimeout(rem)
        return self._raw.readinto(b)

    def fileno(self) -> int:
        return self._raw.fileno()

    def close(self) -> None:
        if not self.closed:
            try:
                self._raw.close()
            finally:
                super().close()


class _DeadlineReader:
    """File-like proxy wrapping HTTPResponse.fp to enforce a single wall-clock deadline."""

    def __init__(self, fp: Any, sock: Any, deadline: float):
        self._fp = fp
        self._sock = sock
        self._deadline = deadline

    def _refresh_timeout(self) -> float:
        rem = _remaining_timeout(self._deadline)
        if self._sock is not None:
            self._sock.settimeout(rem)
        return rem

    def readline(self, *args, **kwargs):
        self._refresh_timeout()
        return self._fp.readline(*args, **kwargs)

    def read(self, *args, **kwargs):
        self._refresh_timeout()
        return self._fp.read(*args, **kwargs)

    def read1(self, *args, **kwargs):
        self._refresh_timeout()
        return self._fp.read1(*args, **kwargs)

    def readinto(self, *args, **kwargs):
        self._refresh_timeout()
        return self._fp.readinto(*args, **kwargs)

    def peek(self, *args, **kwargs):
        self._refresh_timeout()
        return self._fp.peek(*args, **kwargs)

    def close(self):
        return self._fp.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fp, name)


class _HeaderTerminatorTracker:
    """Thin fp proxy recording the final readline result during HTTPResponse.begin()."""

    def __init__(self, fp: Any):
        self._fp = fp
        self.last_line: Optional[bytes] = None

    def readline(self, *args, **kwargs):
        line = self._fp.readline(*args, **kwargs)
        self.last_line = line
        return line

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fp, name)


class _DeadlineHTTPResponse(http.client.HTTPResponse):
    """HTTPResponse enforcing a single wall-clock deadline and strict framing termination."""

    def __init__(self, sock, *args, deadline: Optional[float] = None, **kwargs):
        super().__init__(sock, *args, **kwargs)
        self._deadline = deadline
        if deadline is not None and self.fp is not None:
            fp = self.fp
            if hasattr(fp, "detach") and hasattr(sock, "settimeout"):
                raw = fp.detach()
                if hasattr(raw, "readinto"):
                    fp = io.BufferedReader(_DeadlineRawIO(raw, sock, deadline))
                else:
                    fp = io.BufferedReader(raw)
            self.fp = _DeadlineReader(fp, sock, deadline)

    def begin(self):
        if self.headers is not None:
            return
        orig_fp = self.fp
        tracker = _HeaderTerminatorTracker(orig_fp)
        self.fp = tracker
        try:
            super().begin()
        finally:
            if self.fp is tracker:
                self.fp = orig_fp
        if tracker.last_line not in (b"\r\n", b"\n"):
            self._close_conn()
            raise http.client.IncompleteRead(b"")

    def _read_next_chunk_size(self):
        line = self.fp.readline(http.client._MAXLINE + 1)
        if len(line) > http.client._MAXLINE:
            raise http.client.LineTooLong("chunk size")
        if not line or not line.endswith(b"\n"):
            self._close_conn()
            raise http.client.IncompleteRead(b"")
        i = line.find(b";")
        if i >= 0:
            line = line[:i]
        try:
            return int(line, 16)
        except ValueError:
            self._close_conn()
            raise

    def _read_and_discard_trailer(self):
        while True:
            line = self.fp.readline(http.client._MAXLINE + 1)
            if len(line) > http.client._MAXLINE:
                raise http.client.LineTooLong("trailer line")
            if not line:
                self._close_conn()
                raise http.client.IncompleteRead(b"")
            if line in (b"\r\n", b"\n"):
                break
            if not line.endswith(b"\n"):
                self._close_conn()
                raise http.client.IncompleteRead(b"")


def _resolve_host_with_deadline(host: str, port: int, deadline: float) -> list[Any]:
    """Resolve host via socket.getaddrinfo within the remaining wall-clock deadline."""
    rem = _remaining_timeout(deadline)
    done = threading.Event()
    result: list[Any] = []
    error_box: list[BaseException] = []

    def _worker() -> None:
        try:
            result.extend(socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM))
        except BaseException as exc:
            error_box.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=_worker, name="rfd4-dns-resolve", daemon=True)
    worker.start()
    if not done.wait(rem):
        raise TimeoutError("请求超时")
    if error_box:
        raise error_box[0]
    _remaining_timeout(deadline)
    return result


class _DeadlineConnectionMixin:
    """Mixin enforcing an absolute wall-clock deadline across DNS, TCP/TLS connect, send, and response."""

    response_class = _DeadlineHTTPResponse

    def __init__(self, *args, **kwargs):
        self._deadline: Optional[float] = None
        super().__init__(*args, **kwargs)

    def _apply_deadline_timeout(self) -> Optional[float]:
        deadline = self._deadline
        if deadline is None:
            return None
        rem = _remaining_timeout(deadline)
        self.timeout = rem
        if self.sock is not None:
            self.sock.settimeout(rem)
        return rem

    def _connect_tcp(self) -> None:
        deadline = self._deadline
        if deadline is None:
            http.client.HTTPConnection.connect(self)
            return
        infos = _resolve_host_with_deadline(self.host, self.port, deadline)
        if not infos:
            raise OSError("getaddrinfo returns an empty list")
        last_err: Optional[OSError] = None
        connected_sock: Optional[socket.socket] = None
        for af, socktype, proto, _canonname, sa in infos:
            rem = _remaining_timeout(deadline)
            self.timeout = rem
            sock: Optional[socket.socket] = None
            try:
                sock = socket.socket(af, socktype, proto)
                sock.settimeout(rem)
                if self.source_address:
                    sock.bind(self.source_address)
                sock.connect(sa)
                connected_sock = sock
                last_err = None
                break
            except OSError as exc:
                last_err = exc
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
                if time.monotonic() >= deadline:
                    raise TimeoutError("请求超时") from None
        if connected_sock is None:
            if last_err is not None:
                raise last_err
            raise OSError("getaddrinfo returns an empty list")
        self.sock = connected_sock
        self._apply_deadline_timeout()
        if self._tunnel_host:
            self._tunnel()
            self._apply_deadline_timeout()

    def connect(self):
        self._connect_tcp()

    def send(self, data):
        deadline = self._deadline
        if deadline is not None:
            self._apply_deadline_timeout()
            if isinstance(data, (bytes, bytearray, memoryview)) and len(data) > _CHUNK_SIZE:
                if self.sock is None:
                    if self.auto_open:
                        self.connect()
                    else:
                        raise http.client.NotConnected()
                view = memoryview(data)
                offset = 0
                total = len(view)
                while offset < total:
                    self._apply_deadline_timeout()
                    super().send(view[offset:offset + _CHUNK_SIZE])
                    offset += _CHUNK_SIZE
                return
        super().send(data)

    def getresponse(self):
        self._apply_deadline_timeout()
        prev_cls = self.__dict__.get("response_class")
        base_cls = type(self).response_class

        def _make_response(sock, *args, **kwargs):
            return base_cls(sock, *args, deadline=self._deadline, **kwargs)

        self.response_class = _make_response
        try:
            return super().getresponse()
        finally:
            if prev_cls is None:
                self.__dict__.pop("response_class", None)
            else:
                self.response_class = prev_cls


class _DeadlineHTTPConnection(_DeadlineConnectionMixin, http.client.HTTPConnection):
    pass


class _DeadlineHTTPSConnection(_DeadlineConnectionMixin, http.client.HTTPSConnection):
    def connect(self):
        if self._deadline is None:
            http.client.HTTPSConnection.connect(self)
            return
        self._connect_tcp()
        self._apply_deadline_timeout()
        server_hostname = self._tunnel_host if self._tunnel_host else self.host
        try:
            self.sock = self._context.wrap_socket(self.sock, server_hostname=server_hostname)
        except BaseException:
            if self.sock is not None:
                try:
                    self.sock.close()
                except OSError:
                    pass
                self.sock = None
            raise
        self._apply_deadline_timeout()


class _ConnectionPool:
    """Thread-safe HTTP/HTTPS keep-alive connection pool keyed by (scheme, host, port)."""

    def __init__(self, max_size: int = _DEFAULT_POOL_SIZE, idle_timeout: float = _DEFAULT_IDLE_TIMEOUT):
        self._max_size = max(1, int(max_size))
        self._idle_timeout = float(idle_timeout)
        self._lock = threading.Lock()
        self._pools: dict[tuple[str, str, int], deque[tuple[http.client.HTTPConnection, float]]] = {}
        self._closed = False

    def _create(
        self,
        scheme: str,
        host: str,
        port: int,
        timeout: float,
        ssl_context: Optional[ssl.SSLContext],
    ) -> http.client.HTTPConnection:
        if scheme == "https":
            ctx = ssl_context if ssl_context is not None else ssl.create_default_context()
            return _DeadlineHTTPSConnection(host, port, timeout=timeout, context=ctx)
        return _DeadlineHTTPConnection(host, port, timeout=timeout)

    def acquire(
        self,
        scheme: str,
        host: str,
        port: int,
        timeout: float,
        ssl_context: Optional[ssl.SSLContext] = None,
        *,
        force_fresh: bool = False,
    ) -> tuple[http.client.HTTPConnection, bool]:
        """Acquire a live pooled connection or create a fresh one.

        Returns:
            Tuple of (connection, reused).
        """
        key = (scheme, host, port)
        now = time.monotonic()
        stale: list[http.client.HTTPConnection] = []
        chosen: Optional[http.client.HTTPConnection] = None
        with self._lock:
            if self._closed:
                raise ApiError("客户端连接已关闭")
            if not force_fresh:
                bucket = self._pools.get(key)
                while bucket:
                    conn, last_used = bucket.pop()
                    if now - last_used > self._idle_timeout or not _is_connection_alive(conn):
                        stale.append(conn)
                        continue
                    chosen = conn
                    break
        for conn in stale:
            _close_quietly(conn)
        if chosen is not None:
            if hasattr(chosen, "_deadline"):
                chosen._deadline = None
            chosen.timeout = timeout
            try:
                if chosen.sock is not None:
                    chosen.sock.settimeout(timeout)
                return chosen, True
            except OSError:
                _close_quietly(chosen)
        with self._lock:
            if self._closed:
                raise ApiError("客户端连接已关闭")
        return self._create(scheme, host, port, timeout, ssl_context), False

    def release(
        self,
        scheme: str,
        host: str,
        port: int,
        conn: http.client.HTTPConnection,
    ) -> None:
        """Return a healthy, fully drained connection to the pool."""
        if hasattr(conn, "_deadline"):
            conn._deadline = None
        if getattr(conn, "sock", None) is None:
            _close_quietly(conn)
            return
        key = (scheme, host, port)
        evicted: Optional[http.client.HTTPConnection] = None
        with self._lock:
            if self._closed:
                evicted = conn
            else:
                bucket = self._pools.setdefault(key, deque())
                if len(bucket) >= self._max_size:
                    evicted, _ = bucket.popleft()
                bucket.append((conn, time.monotonic()))
        if evicted is not None:
            _close_quietly(evicted)

    def close_all(self) -> None:
        """Close and discard all pooled connections."""
        to_close: list[http.client.HTTPConnection] = []
        with self._lock:
            self._closed = True
            for bucket in self._pools.values():
                while bucket:
                    conn, _ = bucket.pop()
                    to_close.append(conn)
            self._pools.clear()
        for conn in to_close:
            _close_quietly(conn)


def _set_conn_timeout(
    conn: http.client.HTTPConnection,
    timeout: float,
    response: Optional[http.client.HTTPResponse] = None,
) -> None:
    conn.timeout = timeout
    sock = getattr(conn, "sock", None)
    if sock is not None:
        sock.settimeout(timeout)
    if response is not None:
        fp = getattr(response, "fp", None)
        raw = getattr(fp, "raw", None)
        rsock = getattr(raw, "_sock", None)
        if rsock is not None and rsock is not sock:
            rsock.settimeout(timeout)


def _parse_expected_length(
    response: http.client.HTTPResponse,
    method: str,
    status: int,
) -> tuple[Optional[int], bool]:
    """Parse declared Content-Length when not chunked and body is expected.

    Returns:
        Tuple of (expected_length_or_none, framing_valid).
    """
    if getattr(response, "chunked", False) or method == "HEAD" or status in (204, 304):
        return None, True
    headers = getattr(response, "headers", None)
    if headers is None:
        raw_cl = response.getheader("Content-Length")
        cl_values = [raw_cl] if raw_cl is not None else []
    elif hasattr(headers, "get_all"):
        cl_values = headers.get_all("Content-Length") or []
    else:
        raw_cl = response.getheader("Content-Length")
        cl_values = [raw_cl] if raw_cl is not None else []
    if not cl_values:
        return None, True

    parsed: list[int] = []
    for raw_val in cl_values:
        for part in str(raw_val).split(","):
            token = part.strip()
            if not token:
                continue
            try:
                val = int(token)
            except ValueError:
                return None, False
            if val < 0:
                return None, False
            parsed.append(val)
    if not parsed:
        return None, True
    if len(set(parsed)) > 1:
        return None, False
    return parsed[0], True


def _read_response_body(
    response: http.client.HTTPResponse,
    conn: http.client.HTTPConnection,
    limit: int,
    deadline: float,
) -> tuple[bytes, bool]:
    """Read up to limit + 1 bytes in chunks while enforcing overall deadline."""
    chunks: list[bytes] = []
    total = 0
    remaining = limit + 1
    read_fn = getattr(response, "read1", response.read)
    while remaining > 0:
        rem_time = _remaining_timeout(deadline)
        _set_conn_timeout(conn, rem_time, response)
        chunk = read_fn(min(_CHUNK_SIZE, remaining))
        if not chunk:
            # Python <=3.10 HTTPResponse.read1() leaves response open when Content-Length hits 0;
            # trigger public read() at EOF so _close_conn() marks the response closed for keep-alive reuse.
            if not response.isclosed():
                tail = response.read(0 if getattr(response, "length", None) == 0 else 1)
                if tail:
                    chunks.append(tail)
                    total += len(tail)
                    remaining -= len(tail)
                    continue
            break
        chunks.append(chunk)
        total += len(chunk)
        remaining -= len(chunk)
    return b"".join(chunks), total > limit


def _is_gzip_encoding(content_encoding: Optional[str]) -> bool:
    if not content_encoding:
        return False
    encodings = [part.strip().lower() for part in content_encoding.split(",") if part.strip()]
    return "gzip" in encodings or "x-gzip" in encodings


def _decompress_if_gzip(
    raw: bytes,
    content_encoding: Optional[str],
    limit: int,
    *,
    allow_truncate_at_limit: bool = False,
) -> bytes:
    """Transparently decompress gzip responses while enforcing full trailer validation and byte cap."""
    if not raw or not _is_gzip_encoding(content_encoding):
        return raw
    try:
        out = bytearray()
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            while len(out) <= limit:
                chunk = stream.read(min(_CHUNK_SIZE, limit + 1 - len(out)))
                if not chunk:
                    break
                out.extend(chunk)
        if len(out) > limit:
            if allow_truncate_at_limit:
                return bytes(out[:limit])
            raise ApiError("服务响应过大，请减少本批设计数量。")
        return bytes(out)
    except ApiError:
        raise
    except (OSError, EOFError, zlib.error):
        raise ApiError("服务响应被截断或损坏。") from None


def _can_reuse_connection(response: http.client.HTTPResponse) -> bool:
    if response.will_close or not response.isclosed():
        return False
    conn_header = (response.getheader("Connection") or "").lower()
    if "close" in conn_header:
        return False
    if response.version == 11:
        return True
    return response.version == 10 and "keep-alive" in conn_header


def _sanitize_conflict_field(value: Any, tokens: tuple[str, ...]) -> str:
    if isinstance(value, (dict, list, tuple)):
        cleaned = sanitize_payload(value, extra_tokens=tokens)
        if not cleaned:
            return ""
        return redact_secrets(json.dumps(cleaned, ensure_ascii=False), extra_tokens=tokens)
    return redact_secrets(str(value), extra_tokens=tokens)


def _sanitize_conflict_detail(
    detail: dict[Any, Any],
    tokens: tuple[str, ...],
) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    code = detail.get("code")
    if code is not None:
        safe["code"] = _sanitize_conflict_field(code, tokens)
    message = detail.get("message")
    if message is not None:
        safe["message"] = _sanitize_conflict_field(message, tokens)
    if "revision" in detail:
        rev = detail["revision"]
        if rev is not None and not isinstance(rev, bool):
            try:
                safe["revision"] = int(rev)
            except (TypeError, ValueError):
                pass
    return safe


def _build_http_error(
    status: int,
    raw: bytes,
    content_encoding: Optional[str],
    extra_tokens: Iterable[str] = (),
) -> ApiError:
    tokens = _normalize_extra_tokens(extra_tokens)
    payload = _decompress_if_gzip(
        raw,
        content_encoding,
        MAX_ERROR_BYTES,
        allow_truncate_at_limit=True,
    )
    try:
        parsed = json.loads(payload)
        detail = parsed.get("detail") if isinstance(parsed, dict) else None
    except (ValueError, AttributeError, UnicodeError):
        detail = None

    if status == 409 and isinstance(detail, dict):
        safe_detail: Any = _sanitize_conflict_detail(detail, tokens)
    elif detail is not None:
        safe_detail = sanitize_payload(detail, extra_tokens=tokens)
    else:
        safe_detail = None

    if status in (401, 403):
        message = "认证失败，请检查连接设置中的访问令牌。"
    elif status == 404:
        message = "接口或任务不存在，可能服务尚未更新或会话已经过期。"
    elif isinstance(safe_detail, dict):
        msg_val = safe_detail.get("message")
        if msg_val:
            message = str(msg_val)
        elif safe_detail:
            message = json.dumps(safe_detail, ensure_ascii=False)
        else:
            message = "服务返回 HTTP %s。" % status
    elif isinstance(safe_detail, list):
        message = json.dumps(safe_detail, ensure_ascii=False) if safe_detail else "服务返回 HTTP %s。" % status
    elif safe_detail:
        message = str(safe_detail)
    else:
        message = "服务返回 HTTP %s。" % status

    safe_message = redact_secrets(message, extra_tokens=tokens)
    return ApiError(safe_message, status, safe_detail)


class ApiClient:
    def __init__(self, base_url, token="", timeout=45):
        self.base_url = _normalize_url(base_url)
        parsed = urlsplit(self.base_url)
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("服务地址须为 HTTP(S) 根地址，不能包含账号、密码或查询参数。") from None
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("服务地址须为 HTTP(S) 根地址，不能包含账号、密码或查询参数。")
        if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("远程连接请使用 HTTPS；SSH 转发请填写 http://127.0.0.1:端口。")
        self.token = token.strip()
        self.timeout = timeout
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = port or (443 if parsed.scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self._ssl_context = ssl.create_default_context() if parsed.scheme == "https" else None
        self._pool = _ConnectionPool(max_size=_DEFAULT_POOL_SIZE)
        self._closed = False
        self._batch_edit_supported: Optional[bool] = None
        self._capabilities_cache: Optional[dict[str, Any]] = None

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Cleanly close all pooled HTTP/HTTPS connections."""
        self._closed = True
        self._pool.close_all()

    def __enter__(self) -> ApiClient:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def request(self, method, path, body=None, text=False):
        if not path.startswith("/api/"):
            raise ValueError("Invalid Studio API path")
        method_upper = str(method).upper()
        headers = {
            "Accept": "text/plain" if text else "application/json",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
        }
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        target = self._base_path + path
        payload = self._execute_http(method_upper, target, data, headers)
        try:
            decoded = payload.decode("utf-8")
            return decoded if text else json.loads(decoded)
        except (UnicodeError, ValueError):
            raise ApiError("服务未返回有效数据，请确认连接到已启用 PyMOL API 的 Studio。") from None

    def _secret_tokens(self) -> tuple[str, ...]:
        return (self.token,) if self.token else ()

    def _execute_http(
        self,
        method: str,
        target: str,
        data: Optional[bytes],
        headers: dict[str, str],
    ) -> bytes:
        if self._closed:
            raise ApiError("客户端连接已关闭")
        deadline = time.monotonic() + float(self.timeout)
        max_attempts = 2 if method in _SAFE_RETRY_METHODS else 1

        for attempt in range(max_attempts):
            if self._closed:
                raise ApiError("客户端连接已关闭")
            try:
                rem = _remaining_timeout(deadline)
            except TimeoutError:
                raise ApiError("请求超时") from None
            conn, _reused = self._pool.acquire(
                self._scheme,
                self._host,
                self._port,
                rem,
                self._ssl_context,
                force_fresh=(attempt > 0),
            )
            released = False
            try:
                if self._closed:
                    raise ApiError("客户端连接已关闭")
                if hasattr(conn, "_deadline"):
                    conn._deadline = deadline
                rem = _remaining_timeout(deadline)
                _set_conn_timeout(conn, rem)
                conn.request(method, target, body=data, headers=headers)

                rem = _remaining_timeout(deadline)
                _set_conn_timeout(conn, rem)
                response = conn.getresponse()

                status = response.status
                encoding = response.getheader("Content-Encoding")
                expected_length, framing_valid = _parse_expected_length(response, method, status)
                if not framing_valid:
                    _close_quietly(conn)
                    released = True
                    raise ApiError("服务端响应被截断（连接提前断开）")

                if status in _REDIRECT_STATUSES or status < 200 or status >= 300:
                    raw_err, exceeded = _read_response_body(response, conn, MAX_ERROR_BYTES, deadline)
                    truncated_err = (
                        expected_length is not None
                        and not exceeded
                        and len(raw_err) != expected_length
                    )
                    if truncated_err:
                        _close_quietly(conn)
                        released = True
                        raise ApiError("服务端响应被截断（连接提前断开）")
                    if not exceeded and _is_gzip_encoding(encoding) and raw_err:
                        try:
                            err_payload = _decompress_if_gzip(
                                raw_err,
                                encoding,
                                MAX_ERROR_BYTES,
                                allow_truncate_at_limit=True,
                            )
                            err_encoding = None
                        except ApiError:
                            _close_quietly(conn)
                            released = True
                            raise
                    else:
                        err_payload = raw_err
                        err_encoding = None if exceeded else encoding
                    if not self._closed and not exceeded and _can_reuse_connection(response):
                        self._pool.release(self._scheme, self._host, self._port, conn)
                    else:
                        _close_quietly(conn)
                    released = True
                    raise _build_http_error(
                        status,
                        err_payload,
                        err_encoding,
                        extra_tokens=self._secret_tokens(),
                    )

                if expected_length is not None and expected_length > MAX_RESPONSE_BYTES:
                    _close_quietly(conn)
                    released = True
                    raise ApiError("服务响应过大，请减少本批设计数量。")

                raw_body, exceeded = _read_response_body(response, conn, MAX_RESPONSE_BYTES, deadline)
                if exceeded:
                    _close_quietly(conn)
                    released = True
                    raise ApiError("服务响应过大，请减少本批设计数量。")

                if expected_length is not None and len(raw_body) != expected_length:
                    _close_quietly(conn)
                    released = True
                    raise ApiError("服务端响应被截断（连接提前断开）")

                decoded_body = _decompress_if_gzip(raw_body, encoding, MAX_RESPONSE_BYTES)

                if not self._closed and _can_reuse_connection(response):
                    self._pool.release(self._scheme, self._host, self._port, conn)
                else:
                    _close_quietly(conn)
                released = True

                return decoded_body

            except ApiError:
                if not released:
                    _close_quietly(conn)
                raise
            except http.client.IncompleteRead:
                _close_quietly(conn)
                raise ApiError("服务端响应被截断（连接提前断开）") from None
            except TimeoutError:
                _close_quietly(conn)
                raise ApiError("请求超时") from None
            except _STALE_ERRORS as error:
                _close_quietly(conn)
                if (
                    attempt == 0
                    and not self._closed
                    and method in _SAFE_RETRY_METHODS
                    and time.monotonic() < deadline
                ):
                    continue
                msg = redact_secrets(
                    "连接中断或超时。已提交任务请用原任务 ID 查询，勿重复提交。 (%s)" % type(error).__name__,
                    extra_tokens=self._secret_tokens(),
                )
                raise ApiError(msg) from None
            except (http.client.HTTPException, OSError) as error:
                _close_quietly(conn)
                if time.monotonic() >= deadline or "timed out" in str(error).lower():
                    raise ApiError("请求超时") from None
                msg = redact_secrets(
                    "连接中断或超时。已提交任务请用原任务 ID 查询，勿重复提交。 (%s)" % type(error).__name__,
                    extra_tokens=self._secret_tokens(),
                )
                raise ApiError(msg) from None

        raise ApiError("连接中断或超时。已提交任务请用原任务 ID 查询，勿重复提交。")

    def capabilities(self):
        data = self.request("GET", "/api/pymol/capabilities")
        protocol = data.get("protocol")
        if protocol not in (1, 2):
            raise ApiError("PyMOL API 版本不兼容，请同步更新插件和服务。")
        self._capabilities_cache = data
        features = data.get("features") or []
        if "batch_edit" in features:
            self._batch_edit_supported = True
        elif protocol == 1:
            self._batch_edit_supported = False
        return data

    def create_session(self, **payload):
        return self.request("POST", "/api/pymol/sessions", payload)

    def view(self, session_id):
        return self.request("GET", "/api/pymol/sessions/%s/view" % session_id)

    def session_history(self):
        return self.request("GET", "/api/workspaces")

    def workspace(self, workspace_id):
        return self.request("GET", "/api/workspaces/%s" % workspace_id)

    def open_workspace_structure(self, workspace_id, node_id, as_input=False):
        action = "continue" if as_input else "open"
        return self.request("POST", "/api/workspaces/%s/nodes/%s/%s" % (workspace_id, node_id, action), {})

    def edit(self, session_id, revision, operation, payload):
        return self.request("POST", "/api/pymol/sessions/%s/edit" % session_id,
                            {"revision": revision, "operation": operation, "payload": payload})

    def edit_batch(self, session_id, revision, operations, *, require_atomic=False):
        """Apply multiple edits in one round-trip if supported, else fall back sequentially.

        Args:
            session_id: Target Studio session ID.
            revision: Starting session revision.
            operations: Sequence of (operation, payload) tuples.
            require_atomic: Refuse a sequential fallback for destructive replacements.

        Returns:
            Dict containing at least ``session_id`` and updated ``revision``.
        """
        ops = [(op, dict(pl)) for op, pl in operations]
        if not ops:
            return {"session_id": session_id, "revision": revision, "results": []}

        if self._batch_edit_supported is not False:
            try:
                result = self.request(
                    "POST",
                    "/api/pymol/sessions/%s/edit/batch" % session_id,
                    {
                        "revision": revision,
                        "operations": [{"operation": op, "payload": pl} for op, pl in ops],
                    },
                )
                self._batch_edit_supported = True
                if isinstance(result, dict):
                    rev = result.get("revision")
                    if rev is None and isinstance(result.get("structure"), dict):
                        rev = result["structure"].get("revision")
                    if rev is not None and "revision" not in result:
                        result = dict(result, revision=rev)
                return result
            except ApiError as error:
                if error.status in (404, 405):
                    self._batch_edit_supported = False
                else:
                    raise

        if require_atomic:
            raise ApiError("此节点需要支持批量编辑，才能安全地替换片段。")
        current_sid = session_id
        current_rev = revision
        results: list[dict[str, Any]] = []
        last_result: dict[str, Any] = {}
        for operation, payload in ops:
            step_payload = dict(payload)
            if "expected_revision" in step_payload:
                step_payload["expected_revision"] = current_rev
            step_result = self.edit(current_sid, current_rev, operation, step_payload)
            results.append(step_result)
            last_result = step_result
            if isinstance(step_result, dict):
                current_sid = step_result.get("session_id", current_sid)
                next_rev = step_result.get("revision")
                if next_rev is None and isinstance(step_result.get("structure"), dict):
                    next_rev = step_result["structure"].get("revision")
                if next_rev is not None:
                    current_rev = next_rev

        merged = dict(last_result)
        merged["session_id"] = current_sid
        merged["revision"] = current_rev
        merged["results"] = results
        return merged

    def evaluate_trajectory_all(self, job_id, candidate_index, payload):
        """Evaluate all trajectory frames in one server call (Protocol 2); raises 404 if unsupported."""
        return self.request(
            "POST",
            "/api/pymol/jobs/%s/candidates/%d/trajectory/evaluate-all" % (job_id, int(candidate_index)),
            payload,
        )

    def trajectory_cif(self, job_id, candidate_index):
        """Download multi-model raw trajectory CIF text for a candidate."""
        return self.request(
            "GET",
            "/api/pymol/jobs/%s/candidates/%d/trajectory/cif" % (job_id, int(candidate_index)),
            text=True,
        )

    def cif(self, session_id):
        return self.request("GET", "/api/sessions/%s/cif" % session_id, text=True)

    def submit(self, payload):
        return self.request("POST", "/api/pymol/jobs", payload)

    def job(self, job_id):
        return self.request("GET", "/api/pymol/jobs/%s" % job_id)

    def cancel(self, job_id):
        return self.request("POST", "/api/pymol/jobs/%s/cancel" % job_id, {})

    def cancel_job(self, job_id):
        return self.cancel(job_id)


@dataclass
class EndpointConfig:
    url: str
    label: str = ""
    token: str = ""
    enabled: bool = True

    def __post_init__(self) -> None:
        self.url = _normalize_url(self.url)
        self.label = str(self.label or "").strip()
        self.token = str(self.token or "").strip()
        self.enabled = bool(self.enabled)


@dataclass
class EndpointState:
    config: EndpointConfig
    api: Optional[ApiClient] = None
    capabilities: dict[str, Any] = field(default_factory=dict)
    backend_ids: list[str] = field(default_factory=list)
    default_backend: str = ""
    connected: bool = False
    error: Optional[str] = None
    latency_ms: Optional[float] = None


class EndpointPool:
    """Thread-safe pool managing 1..N Studio endpoints with one primary endpoint."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._endpoints: dict[str, EndpointState] = {}
        self._probe_seq: dict[str, int] = {}
        self._primary_url: Optional[str] = None
        self._closed: bool = False

    def _bump_probe_seq_locked(self, url: str) -> int:
        seq = self._probe_seq.get(url, 0) + 1
        self._probe_seq[url] = seq
        return seq

    @property
    def primary_url(self) -> Optional[str]:
        with self._lock:
            return self._primary_url

    def set_primary(self, url: str) -> None:
        norm = _normalize_url(url)
        with self._lock:
            if norm not in self._endpoints:
                raise KeyError("Unknown endpoint: %s" % norm)
            self._primary_url = norm

    @property
    def primary_state(self) -> Optional[EndpointState]:
        with self._lock:
            return self._endpoints.get(self._primary_url) if self._primary_url else None

    @property
    def primary_api(self) -> Optional[ApiClient]:
        with self._lock:
            if self._closed:
                return None
            state = self._endpoints.get(self._primary_url) if self._primary_url else None
            if (
                state is None
                or not state.config.enabled
                or not state.connected
                or state.api is None
                or state.api.closed
            ):
                return None
            return state.api

    def add_or_update(
        self,
        url: str,
        token: str = "",
        label: str = "",
        enabled: bool = True,
    ) -> EndpointState:
        cfg = EndpointConfig(url=url, label=label, token=token, enabled=enabled)
        old_api: Optional[ApiClient] = None
        with self._lock:
            self._bump_probe_seq_locked(cfg.url)
            existing = self._endpoints.get(cfg.url)
            if existing is None:
                state = EndpointState(config=cfg)
                self._endpoints[cfg.url] = state
            else:
                token_changed = existing.config.token != cfg.token
                existing.config = cfg
                if self._closed or not cfg.enabled or token_changed:
                    old_api = existing.api
                    existing.api = None
                    existing.connected = False
                    if not cfg.enabled:
                        existing.error = None
                        existing.latency_ms = None
                state = existing
            if self._primary_url is None and cfg.enabled:
                self._primary_url = cfg.url
        if old_api is not None:
            old_api.close()
        return state

    def register_connected(
        self,
        url: str,
        api: ApiClient,
        capabilities: dict[str, Any],
        latency_ms: Optional[float] = None,
    ) -> EndpointState:
        """Attach an already-verified ApiClient and capabilities to an endpoint entry."""
        norm = _normalize_url(url)
        old_api: Optional[ApiClient] = None
        backend_ids = list(capabilities.get("backend_ids") or ["default"])
        default_backend = str(capabilities.get("default_backend") or (backend_ids[0] if backend_ids else "default"))
        with self._lock:
            if self._closed:
                raise RuntimeError("EndpointPool is closed")
            state = self._endpoints.get(norm)
            if state is None:
                raise KeyError("Unknown endpoint: %s" % norm)
            self._bump_probe_seq_locked(norm)
            if state.api is not None and state.api is not api:
                old_api = state.api
            state.api = api
            state.capabilities = dict(capabilities)
            state.backend_ids = backend_ids
            state.default_backend = default_backend
            state.connected = True
            state.error = None
            state.latency_ms = latency_ms
        if old_api is not None:
            old_api.close()
        return state

    def remove(self, url: str) -> Optional[EndpointState]:
        norm = _normalize_url(url)
        removed: Optional[EndpointState] = None
        with self._lock:
            self._bump_probe_seq_locked(norm)
            removed = self._endpoints.pop(norm, None)
            if self._primary_url == norm:
                self._primary_url = next(
                    (u for u, st in self._endpoints.items() if st.config.enabled),
                    next(iter(self._endpoints), None),
                )
        if removed is not None and removed.api is not None:
            removed.api.close()
            removed.api = None
        return removed

    def connect_endpoint(self, url: str, timeout: float = 45) -> EndpointState:
        norm = _normalize_url(url)
        with self._lock:
            state = self._endpoints.get(norm)
            if self._closed:
                if state is not None:
                    return state
                return EndpointState(config=EndpointConfig(url=norm), connected=False, error="连接池已关闭")
            if state is None:
                raise KeyError("Unknown endpoint: %s" % norm)
            probe_seq = self._bump_probe_seq_locked(norm)
            cfg = EndpointConfig(
                url=state.config.url,
                label=state.config.label,
                token=state.config.token,
                enabled=state.config.enabled,
            )

        new_api: Optional[ApiClient] = None
        old_api: Optional[ApiClient] = None
        try:
            new_api = ApiClient(cfg.url, cfg.token, timeout=timeout)
            started = time.perf_counter()
            caps = new_api.capabilities()
            latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
            backend_ids = list(caps.get("backend_ids") or ["default"])
            default_backend = str(caps.get("default_backend") or (backend_ids[0] if backend_ids else "default"))
            with self._lock:
                current = self._endpoints.get(norm)
                if self._closed or current is None or self._probe_seq.get(norm) != probe_seq:
                    old_api = new_api
                    return EndpointState(
                        config=cfg,
                        capabilities=caps,
                        backend_ids=backend_ids,
                        default_backend=default_backend,
                        connected=False,
                        latency_ms=latency_ms,
                    )
                old_api = current.api
                current.api = new_api
                current.capabilities = caps
                current.backend_ids = backend_ids
                current.default_backend = default_backend
                current.connected = True
                current.error = None
                current.latency_ms = latency_ms
                result_state = current
        except Exception as exc:
            if new_api is not None:
                new_api.close()
                new_api = None
            safe_err = redact_secrets(str(exc), extra_tokens=(cfg.token,) if cfg.token else ())
            with self._lock:
                current = self._endpoints.get(norm)
                if self._closed or current is None or self._probe_seq.get(norm) != probe_seq:
                    return EndpointState(config=cfg, connected=False, error=safe_err)
                old_api = current.api
                current.api = None
                current.connected = False
                current.error = safe_err
                current.latency_ms = None
                result_state = current
        finally:
            if old_api is not None:
                old_api.close()
        return result_state

    def connect_all(self, timeout: float = 45) -> dict[str, EndpointState]:
        with self._lock:
            if self._closed:
                return {
                    u: st
                    for u, st in self._endpoints.items()
                    if st.config.enabled
                }
            urls = [u for u, st in self._endpoints.items() if st.config.enabled]
        if not urls:
            return {}
        results: dict[str, EndpointState] = {}
        with ThreadPoolExecutor(max_workers=min(8, len(urls))) as executor:
            futures = {u: executor.submit(self.connect_endpoint, u, timeout) for u in urls}
            for u, future in futures.items():
                results[u] = future.result()
        return results

    def all_targets(self) -> list[tuple[str, str, str]]:
        """Return (endpoint_url, backend_id, display_label) across all connected endpoints."""
        with self._lock:
            if self._closed:
                return []
            connected = [
                st for st in self._endpoints.values()
                if st.config.enabled and st.connected and st.api is not None and not st.api.closed
            ]
        multi = len(connected) > 1
        targets: list[tuple[str, str, str]] = []
        for state in connected:
            ep_url = state.config.url
            ep_label = state.config.label or urlsplit(ep_url).netloc or ep_url
            backends = state.backend_ids or [state.default_backend or "default"]
            for backend_id in backends:
                if multi or state.config.label:
                    display = "%s · %s" % (ep_label, backend_id)
                else:
                    display = backend_id
                targets.append((ep_url, backend_id, display))
        return targets

    def get_api(self, url: str) -> Optional[ApiClient]:
        norm = _normalize_url(url)
        with self._lock:
            if self._closed:
                return None
            state = self._endpoints.get(norm)
            if (
                state is None
                or not state.config.enabled
                or not state.connected
                or state.api is None
                or state.api.closed
            ):
                return None
            return state.api

    def get_state(self, url: str) -> Optional[EndpointState]:
        norm = _normalize_url(url)
        with self._lock:
            return self._endpoints.get(norm)

    def states(self) -> list[EndpointState]:
        with self._lock:
            return list(self._endpoints.values())

    def serialize_configs(self) -> list[dict[str, Any]]:
        """Serialize endpoint configs WITHOUT tokens for safe persistence."""
        with self._lock:
            return [
                {
                    "url": st.config.url,
                    "label": st.config.label,
                    "enabled": bool(st.config.enabled),
                }
                for st in self._endpoints.values()
            ]

    def close_all(self) -> None:
        with self._lock:
            self._closed = True
            for url in set(self._endpoints.keys()) | set(self._probe_seq.keys()):
                self._bump_probe_seq_locked(url)
            apis = [st.api for st in self._endpoints.values() if st.api is not None]
            for st in self._endpoints.values():
                st.api = None
                st.connected = False
        for api in apis:
            api.close()

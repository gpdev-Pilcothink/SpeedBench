"""Pooled HTTP and OpenAI-compatible streaming requests."""

from __future__ import annotations

import http.client
import ipaddress
import json
import select
import socket
import ssl
from contextlib import contextmanager
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from threading import Timer
from time import perf_counter
from urllib.parse import urlsplit

from . import __version__, control


class EndpointError(Exception):
    """An endpoint failed to serve a benchmark request."""


def server_url(address: str) -> str:
    """Expand a bare server IP or host:port while preserving explicit base URLs."""
    address = address.strip().strip('"').strip()
    if not address or any(c.isspace() for c in address) or address.startswith(("%", "$", "-", "/")):
        raise ValueError("Enter the server IP or host:port directly.")
    if "://" in address:
        url = address
    else:
        try:
            if ipaddress.ip_address(address).version == 6:
                address = f"[{address}]"
        except ValueError:
            pass
        parts = urlsplit("http://" + address)
        host = parts.hostname or ""
        if not host or ("." not in host and ":" not in host and host != "localhost" and parts.port is None):
            raise ValueError("Enter a server IP, host:port, or full HTTP(S) URL.")
        if parts.port is None:
            parts = parts._replace(netloc=parts.netloc + ":8000")
        url = parts.geturl()
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or parsed.port == 0 or "\\" in url or "%" in parsed.netloc):
        raise ValueError("Check the server address and port.")
    return url


def _interrupt_read(sock):
    """Wake even a blocking header/body read if a check exceeds its deadline."""
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # The response was already closed.


class Endpoint:
    def __init__(self, url: str, timeout: float, key: str | None = None):
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.query or parsed.fragment):
            raise ValueError("URL must be an HTTP(S) address without credentials, a query or a fragment")
        self.origin = (parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        self.path = parsed.path.rstrip("/")
        self.timeout = timeout
        self.headers = {"User-Agent": f"SpeedBench/{__version__}"}
        if key:
            self.headers["Authorization"] = f"Bearer {key}"
        self.connections: SimpleQueue[http.client.HTTPConnection] = SimpleQueue()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        while True:
            try:
                self.connections.get_nowait().close()
            except Empty:
                return

    def _take_idle(self):
        """A peer can close a pooled connection while another long stream is running."""
        while True:
            try:
                conn = self.connections.get_nowait()
            except Empty:
                return None
            sock = conn.sock
            if sock is not None:
                try:
                    # A fully drained, idle HTTP/1.1 socket has nothing to read.
                    # EOF, errors or unexpected bytes all require a fresh connection.
                    readable, _, exceptional = select.select([sock], [], [sock], 0)
                    if not readable and not exceptional:
                        return conn
                except (OSError, ValueError):
                    pass
            conn.close()

    @contextmanager
    def open(self, method, path, body=None, *, accept="application/json", on_sent=None, deadline=None):
        # A timed check owns its socket so its timer cannot interrupt a later request.
        timeout = self.timeout if deadline is None else max(.001, deadline - perf_counter())
        conn = self._take_idle() if method == "POST" and deadline is None else None
        if conn is None:
            scheme, host, port = self.origin
            if scheme == "https":
                conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ssl.create_default_context())
            else:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
        headers = {**self.headers, "Accept": accept}
        if method == "GET":
            headers["Connection"] = "close"
        if body is not None:
            headers["Content-Type"] = "application/json"
        reuse = False
        timer = None
        try:
            control.checkpoint()
            if conn.sock is None:
                conn.connect()
            with control.watch_socket(conn.sock):
                if deadline is not None:
                    remaining = deadline - perf_counter()
                    if remaining <= 0:
                        raise TimeoutError
                    conn.sock.settimeout(remaining)
                    timer = Timer(remaining, _interrupt_read, args=(conn.sock,))
                    timer.daemon = True
                    timer.start()
                conn.request(method, path, body=body, headers=headers)
                if on_sent is not None:
                    on_sent(perf_counter())
                response = conn.getresponse()
                with response:
                    if not 200 <= response.status < 300:
                        raise EndpointError(f"HTTP {response.status}")
                    yield response
                    reuse = deadline is None and method == "POST" and response.isclosed() and not response.will_close
        except TimeoutError as exc:
            if deadline is not None:
                raise EndpointError("Request deadline exceeded") from exc
            raise EndpointError(f"Network timeout after {self.timeout:g}s without progress") from exc
        except (http.client.HTTPException, OSError) as exc:
            raise EndpointError(f"Connection failed ({type(exc).__name__})") from exc
        finally:
            if timer is not None:
                timer.cancel()
            if reuse:
                self.connections.put(conn)
            else:
                conn.close()


def api_path(path: str) -> str:
    if path.endswith("/chat/completions"):
        return path.removesuffix("/chat/completions")
    return path if path.endswith("/v1") else path + "/v1"


@control.interruptible
def discover_model(endpoint: Endpoint, api: str) -> tuple[str, int]:
    try:
        with endpoint.open("GET", api + "/models") as response:
            payload = json.load(response)
        entries = payload.get("data", []) if isinstance(payload, dict) else []
        if not isinstance(entries, list):
            raise ValueError("expected an OpenAI-compatible data array")
        ids = list(dict.fromkeys(
            row["id"] for row in entries
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
        ))
        if not ids:
            raise ValueError("no model IDs returned")
    except (EndpointError, ValueError) as exc:
        raise EndpointError(f"Model discovery failed via GET {api}/models: {exc}. Supply --model MODEL_ID.") from exc
    return ids[0], len(ids)


def token_count(value):
    return value if type(value) is int and value >= 0 else None


@control.interruptible
def count_chat_input(endpoint: Endpoint, api: str, model: str, prompt: str) -> int | None:
    """Try a chat-aware token count on the same server, without requesting generation."""
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       "add_generation_prompt": True}, ensure_ascii=False).encode()
    try:
        with endpoint.open("POST", api.removesuffix("/v1") + "/tokenize", body) as response:
            # Some servers also return the full ID list, up to one million IDs.
            data = json.loads(response.read(16 * 1024 * 1024))
    except (EndpointError, ValueError):
        return None
    count = token_count(data.get("count")) if isinstance(data, dict) else None
    if not count or ("tokens" in data and
                     (not isinstance(data["tokens"], list) or len(data["tokens"]) != count)):
        return None
    return count


def sse_events(response):
    """Timestamp each body read. The socket limits idle waits, not stream duration."""
    lines = []
    pending = b""
    while block := response.read1(65536):
        received = perf_counter()
        # A proxy may deliver multiple events in a single read. Parsing them
        # sequentially does not establish separate token arrival times.
        parts = (pending + block).split(b"\n")
        pending = parts.pop()
        for raw in parts:
            line = raw.removesuffix(b"\r")
            if not line and lines:
                yield received, b"\n".join(lines)
                lines.clear()
            elif line.startswith(b"data:"):
                lines.append(line[5:].removeprefix(b" "))
    if pending.startswith(b"data:"):
        lines.append(pending[5:].removeprefix(b" ").removesuffix(b"\r"))
    if lines:
        yield received, b"\n".join(lines)


@dataclass
class Completion:
    text: str = ""
    reasoning: str = ""
    first_chunk: str = ""
    first_usage_tokens: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None
    request_start_s: float | None = None
    first_response_s: float | None = None
    send_ms: float | None = None
    ttfr_ms: float | None = None
    ttft_ms: float | None = None
    ttfo_ms: float | None = None
    e2e_ms: float | None = None
    elapsed_ms: float = 0.0
    finish_reason: str | None = None
    chunks: int = 0
    error: str | None = None
    output_events: list[dict] = field(default_factory=list)


def event_counts(choice, delta, cumulative, previous):
    """Return this output's exact token increment and the new cumulative count."""
    ids = choice.get("token_ids")
    if ids is None:
        ids = delta.get("token_ids")
    direct = None
    if isinstance(ids, list) and ids and all(token_count(i) is not None for i in ids):
        direct = len(ids)

    if cumulative is not None and previous is not None:
        increment = cumulative - previous
        if increment <= 0 or (direct is not None and direct != increment):
            return None, None
        return increment, cumulative
    if direct is not None and previous is not None:
        return direct, previous + direct
    # A later counter can re-establish the baseline, but cannot locate missing
    # tokens in time. Never assign a gap's entire increase to the latest event.
    return direct, cumulative


@control.interruptible
def complete(endpoint: Endpoint, api: str, model: str, prompt: str, output_tokens: int,
             temperature: float | None = None, *, event_origin: float | None = None,
             warmup: bool = False, total_timeout: float | None = None) -> Completion:
    payload = {
        "model": model, "messages": [{"role": "user", "content": prompt}],
        "stream": True, "stream_options": {"include_usage": True},
        "max_tokens": output_tokens,
    }
    if temperature is not None:
        payload["temperature"] = temperature
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    result = Completion()
    content, thoughts = [], []
    previous_tokens = 0

    def mark_sent(when):
        result.send_ms = (when - started) * 1000

    started = perf_counter()
    if event_origin is None:
        event_origin = started
    result.request_start_s = started - event_origin
    done = False
    options = {} if total_timeout is None else {"deadline": started + total_timeout}
    try:
        with endpoint.open("POST", api + "/chat/completions", body,
                           accept="text/event-stream", on_sent=mark_sent, **options) as response:
            for received, data in sse_events(response):
                observed = (received - started) * 1000
                if data.strip() == b"[DONE]":
                    done = True
                    # Consume the HTTP terminator so the next request can reuse this connection.
                    response.read()
                    break
                event = json.loads(data)
                if not isinstance(event, dict):
                    raise EndpointError("Expected a JSON object in the SSE data")
                if event.get("error"):
                    raise EndpointError("Server sent a streaming error")
                usage = event.get("usage")
                reported = token_count(usage.get("completion_tokens")) if isinstance(usage, dict) else None
                if isinstance(usage, dict):
                    prompt_count = token_count(usage.get("prompt_tokens"))
                    if prompt_count is not None:
                        result.prompt_tokens = prompt_count
                    for group, name, attribute in (
                        ("prompt_tokens_details", "cached_tokens", "cached_tokens"),
                        ("completion_tokens_details", "reasoning_tokens", "reasoning_tokens"),
                    ):
                        details = usage.get(group)
                        count = token_count(details.get(name)) if isinstance(details, dict) else None
                        if count is not None:
                            setattr(result, attribute, count)
                choices = event.get("choices")
                choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
                if isinstance(choice.get("finish_reason"), str):
                    result.finish_reason = choice["finish_reason"]
                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    delta = {}
                # TTFR can precede text. A role or an empty content string is
                # a response, while a usage trailer or heartbeat is not.
                if result.ttfr_ms is None and (
                    delta.get("role") == "assistant"
                    or any(isinstance(delta.get(k), str) for k in ("content", "reasoning", "reasoning_content"))
                ):
                    result.ttfr_ms = observed
                    result.first_response_s = received - event_origin
                text = delta.get("content")
                thought = delta.get("reasoning_content") or delta.get("reasoning")
                text = text if isinstance(text, str) else ""
                thought = thought if isinstance(thought, str) else ""
                if text:
                    content.append(text)
                    if result.ttfo_ms is None:
                        result.ttfo_ms = observed
                if thought:
                    thoughts.append(thought)
                # New output invalidates a partial usage total from an earlier event.
                if reported is not None or text or thought:
                    result.completion_tokens = reported
                if text or thought:
                    tokens, previous_tokens = event_counts(choice, delta, reported, previous_tokens)
                    result.output_events.append({"received_s": received - event_origin, "tokens": tokens})
                    if result.ttft_ms is None:
                        result.ttft_ms = observed
                        result.first_chunk = thought + text
                        result.first_usage_tokens = previous_tokens
                    elif observed == result.ttft_ms:
                        result.first_chunk += thought + text
                        result.first_usage_tokens = previous_tokens
                    result.e2e_ms = observed
                    result.chunks += 1
                elif reported is not None:
                    # Metadata can advance a counter, but is never an output arrival.
                    previous_tokens = reported
        if not done and result.finish_reason is None:
            raise EndpointError("Stream ended without [DONE] or a finish reason")
        if result.finish_reason in {"error", "cancelled", "canceled", "abort", "aborted"}:
            raise EndpointError(f"Generation ended with finish reason {result.finish_reason}")
        if not result.chunks and not (warmup and result.ttfr_ms is not None):
            raise EndpointError("Stream completed without generated text")
    except (EndpointError, ValueError) as exc:
        result.error = str(exc)
    result.elapsed_ms = (perf_counter() - started) * 1000
    if total_timeout is not None and result.elapsed_ms >= total_timeout * 1000:
        result.error = "Request deadline exceeded"
    result.text = "".join(content)
    result.reasoning = "".join(thoughts)
    return result

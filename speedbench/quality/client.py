"""One OpenAI-compatible streaming conversation per item. No response logging."""

from __future__ import annotations

import json
from dataclasses import dataclass
from time import perf_counter

from .. import control
from ..api import EndpointError, sse_events
from .grading import answer, decode_json, grade
from .simulation import simulate


MAX_WIRE = 8 * 1024 * 1024
CALL_CAP = 12
TURNS = {"functions": 16, "agent": 32, "terminal": 18}


class ActionLimit(Exception):
    """A well-formed model turn asked for too many actions."""


@dataclass
class Reply:
    text: str
    calls: list
    reasoning: dict
    finish: str | None = None


def _bounded(response):
    class Reader:
        size = 0

        def read1(self, size):
            block = response.read1(size)
            self.size += len(block)
            if self.size > MAX_WIRE:
                raise EndpointError("Response too large")
            return block
    return Reader()


def _events(response):
    if "application/json" in response.getheader("Content-Type", "").lower():
        data = response.read(MAX_WIRE + 1)
        if len(data) > MAX_WIRE:
            raise EndpointError("Response too large")
        yield json.loads(data)
        yield None
        return
    for _, raw in sse_events(_bounded(response)):
        if raw.strip() == b"[DONE]":
            yield None
            return
        yield json.loads(raw)


def _reply(response):
    content, calls, reasoning = [], {}, {}
    finish = None
    seen = done = False
    for event in _events(response):
        if event is None:
            done = True
            break
        if not isinstance(event, dict) or event.get("error"):
            raise EndpointError("Streaming error")
        if not event.get("choices"):
            continue
        choice = event["choices"][0]
        if choice.get("finish_reason"):
            finish = choice["finish_reason"]
        delta = choice.get("delta") or choice.get("message") or {}
        if not isinstance(delta, dict):
            raise EndpointError("Invalid reply")
        if delta.get("content") is not None:
            if not isinstance(delta["content"], str):
                raise EndpointError("Expected text content")
            content.append(delta["content"])
        for key in ("reasoning_content", "reasoning"):
            if isinstance(delta.get(key), str):
                reasoning.setdefault(key, []).append(delta[key])
        seen |= bool(delta or finish)
        for pos, piece in enumerate(delta.get("tool_calls") or []):
            idx = piece.get("index", pos)
            if type(idx) is not int or idx < 0:
                raise EndpointError("Invalid tool index")
            if idx >= CALL_CAP:
                raise ActionLimit
            call = calls.setdefault(idx, {"id": "", "name": [], "arguments": []})
            if piece.get("id"):
                call["id"] = piece["id"]
            fn = piece.get("function") or {}
            call["name"].append(fn.get("name") or "")
            args = fn.get("arguments")
            if isinstance(args, dict):
                args = json.dumps(args)
            call["arguments"].append(args or "")
    if not seen or not (finish or done):
        raise EndpointError("Incomplete stream")
    parsed = []
    for i, row in sorted(calls.items()):
        identifier = row["id"] or f"call_{i}"
        if not isinstance(identifier, str):
            raise EndpointError("Invalid tool id")
        parsed.append({"id": identifier, "type": "function",
                       "function": {"name": "".join(row["name"]), "arguments": "".join(row["arguments"])}})
    return Reply("".join(content), parsed, {k: "".join(v) for k, v in reasoning.items()}, finish)


@control.interruptible
def chat(endpoint, api, model, settings, messages, tools, deadline):
    body = {"model": model, "messages": messages, "stream": True, "max_tokens": settings["max_output_tokens"]}
    if settings["temperature"] is not None:
        body["temperature"] = settings["temperature"]
    if tools:
        body["tools"] = [{"type": "function", "function": tool} for tool in tools]
    if perf_counter() >= deadline:
        raise EndpointError("Question timeout")
    try:
        with endpoint.open("POST", api + "/chat/completions", json.dumps(body, allow_nan=False).encode(),
                           accept="text/event-stream", deadline=deadline) as response:
            return _reply(response)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        raise EndpointError("Malformed response") from None


def _requested(reply, native):
    if native:
        return [(c["function"]["name"], decode_json(c["function"]["arguments"])) for c in reply.calls]
    payload = decode_json(answer(reply.text))
    if not isinstance(payload, dict) or set(payload) != {"calls"} or not isinstance(payload["calls"], list):
        raise ValueError
    if any(not isinstance(c, dict) or set(c) != {"name", "arguments"} for c in payload["calls"]):
        raise ValueError
    return [(c["name"], c["arguments"]) for c in payload["calls"]]


def evaluate(item, endpoint, api, model, settings, runner):
    deadline = perf_counter() + settings["timeout"]
    sim = simulate(item)
    prompt = item["prompt"]
    native = settings["tool_mode"] == "native"
    tools = list(sim.tools.values()) if sim else []
    if sim:
        limit = TURNS[item["domain"]]
        prompt += (f"\nUse at most {limit} turns and {CALL_CAP} calls per turn, executed in order. "
                   "Evaluation stops once the goal is reached. Use the provided tools to act.")
        if not native:
            prompt += ('\nTools in this task accept JSON. On each turn respond only with '
                       '{"calls":[{"name":"tool_name","arguments":{}}]} using the actual arguments. '
                       'You will receive the results before the next turn.\n' + json.dumps(tools))
    else:
        limit = 1
    messages = [{"role": "user", "content": prompt}]
    for _ in range(limit):
        control.checkpoint()
        try:
            reply = chat(endpoint, api, model, settings, messages, tools if native else [], deadline)
        except ActionLimit:
            return False
        if not sim:
            return grade(item, reply.text, runner)
        try:
            requests = _requested(reply, native)
        except (ValueError, TypeError, KeyError, RecursionError):
            return False
        if not requests or len(requests) > CALL_CAP:
            return False
        results = [sim.call(name, args) for name, args in requests]
        if sim.success():
            return True
        if native:
            messages.append({"role": "assistant", "content": reply.text or None,
                             "tool_calls": reply.calls, **reply.reasoning})
            for call, observation in zip(reply.calls, results):
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": json.dumps(observation)})
        else:
            messages.append({"role": "assistant", "content": answer(reply.text)})
            messages.append({"role": "user", "content": json.dumps({"results": results})})
        if sum(len(str(msg)) for msg in messages) > 524288:
            return False
    return False

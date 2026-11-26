"""Stand-in for the Anthropic client. Records every request exactly as the
gateway handed it to the SDK; never touches the network.

`reply` is a string (the answer), a list of tool calls
[{"name": ..., "input": {...}}], a callable(request) returning either, or a
list of those to play back one per API call (the last one repeats)."""
from __future__ import annotations

import copy
import itertools
from types import SimpleNamespace

_ids = itertools.count(1)


class FakeAnthropic:
    def __init__(self, reply="תשובה לדוגמה.", chunk_size: int = 9) -> None:
        self.requests: list[dict] = []
        self.script = reply if isinstance(reply, list) and not _is_tool_calls(reply) else [reply]
        self.chunk_size = chunk_size
        self.messages = self

    def stream(self, **request):
        self.requests.append(copy.deepcopy(request))
        step = self.script[min(len(self.requests), len(self.script)) - 1]
        if callable(step):
            step = step(request)
        return _FakeStream(step, self.chunk_size)

    def create(self, **request):  # the gateway must stream; anything else is a bug
        raise AssertionError("gateway must use messages.stream")


def _is_tool_calls(value) -> bool:
    return isinstance(value, list) and bool(value) and all(
        isinstance(v, dict) and "name" in v for v in value
    )


class _FakeStream:
    def __init__(self, step, chunk_size: int) -> None:
        if _is_tool_calls(step):
            self._chunks = []
            self._content = [
                # Opaque signature, as a real thinking block carries.
                SimpleNamespace(type="thinking", thinking="", signature="c2lnMTIzNDU2Nzgy"),
                *(
                    SimpleNamespace(type="tool_use", id=f"toolu_{next(_ids):06d}", name=c["name"], input=c["input"])
                    for c in step
                ),
            ]
            self._stop = "tool_use"
        else:
            self._chunks = [step[i : i + chunk_size] for i in range(0, len(step), chunk_size)]
            self._content = [SimpleNamespace(type="text", text=step)]
            self._stop = "end_turn"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def text_stream(self):
        yield from self._chunks

    def get_final_message(self):
        return SimpleNamespace(
            content=self._content,
            usage=SimpleNamespace(input_tokens=321, output_tokens=45),
            stop_reason=self._stop,
        )


def tool_results(request: dict) -> list[dict]:
    """The tool_result blocks of the latest user message."""
    content = request["messages"][-1]["content"]
    return [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]

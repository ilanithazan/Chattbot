"""Stand-in for the Anthropic client. Records every request exactly as the
gateway handed it to the SDK; never touches the network."""
from __future__ import annotations

import copy
from types import SimpleNamespace


class FakeAnthropic:
    def __init__(self, reply="תשובה לדוגמה.", chunk_size: int = 9) -> None:
        self.requests: list[dict] = []
        self.reply = reply  # str, or callable(request) -> str
        self.chunk_size = chunk_size
        self.messages = self

    def stream(self, **request):
        self.requests.append(copy.deepcopy(request))
        text = self.reply(request) if callable(self.reply) else self.reply
        return _FakeStream(text, self.chunk_size)

    def create(self, **request):  # the gateway must stream; anything else is a bug
        raise AssertionError("gateway must use messages.stream")


class _FakeStream:
    def __init__(self, text: str, chunk_size: int) -> None:
        self._chunks = [text[i : i + chunk_size] for i in range(0, len(text), chunk_size)]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def text_stream(self):
        yield from self._chunks

    def get_final_message(self):
        return SimpleNamespace(
            usage=SimpleNamespace(input_tokens=321, output_tokens=45), stop_reason="end_turn"
        )

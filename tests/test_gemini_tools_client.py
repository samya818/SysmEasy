import json
from io import BytesIO
from unittest.mock import patch

import pytest

from sysmeasy.contracts.gemini_tools_client import GeminiToolsClient


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._buf = BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_client_requires_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiToolsClient(api_key="")


def test_parse_text_response():
    fake_payload = {
        "candidates": [
            {"content": {"parts": [{"text": "Quelle est la tension batterie ?"}]}}
        ]
    }
    client = GeminiToolsClient(api_key="test-key", model="gemini-2.5-flash")
    with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(fake_payload)):
        res = client.chat_with_tools(
            system_prompt="Tu es un assistant.",
            contents=[{"role": "user", "parts": [{"text": "Bonjour"}]}],
        )
    assert res.text == "Quelle est la tension batterie ?"
    assert res.tool_calls == []
    assert res.model == "gemini-2.5-flash"


def test_parse_function_call_response():
    fake_payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "functionCall": {
                                "name": "calculate_mass",
                                "args": {"items": [1.5, 2.0]},
                            }
                        }
                    ]
                }
            }
        ]
    }
    client = GeminiToolsClient(api_key="test-key", model="gemini-2.5-flash")
    tools = [
        {
            "name": "calculate_mass",
            "description": "Calcule la masse totale.",
            "parameters": {
                "type": "object",
                "properties": {"items": {"type": "array"}},
            },
        }
    ]
    with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(fake_payload)):
        res = client.chat_with_tools(
            system_prompt="Utilise les outils.",
            contents=[{"role": "user", "parts": [{"text": "Calcule 1.5 + 2.0"}]}],
            tools=tools,
        )
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0].name == "calculate_mass"
    assert res.tool_calls[0].args == {"items": [1.5, 2.0]}

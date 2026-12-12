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


def test_missing_thought_signature_is_filled_but_real_ones_are_kept():
    from sysmeasy.contracts.gemini_tools_client import ensure_thought_signatures

    history = [
        {"role": "user", "parts": [{"text": "go"}]},
        {"role": "model", "parts": [{"functionCall": {"name": "run_modeler", "args": {}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "run_modeler", "response": {}}}]},
        {"role": "model", "parts": [
            {"functionCall": {"name": "a", "args": {}}, "thoughtSignature": "REAL"},
            {"functionCall": {"name": "b", "args": {}}},
        ]},
    ]
    fixed = ensure_thought_signatures(history)
    assert fixed[1]["parts"][0]["thoughtSignature"] == "skip_thought_signature_validator"
    assert fixed[3]["parts"][0]["thoughtSignature"] == "REAL"
    assert "thoughtSignature" not in fixed[3]["parts"][1]
    assert "thoughtSignature" not in history[1]["parts"][0]


def test_client_sticks_to_the_model_that_answered():
    client = GeminiToolsClient(api_key="k", model="m1")
    client.models = ["m1", "m2"]
    with patch("urllib.request.urlopen") as urlopen:
        urlopen.side_effect = [
            __import__("urllib.error").error.HTTPError("u", 429, "quota", {}, BytesIO(b"{}")),
        ] + [_FakeHTTPResponse({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})]
        with patch("time.sleep"):
            resp = client.chat_with_tools("sys", [{"role": "user", "parts": [{"text": "x"}]}])
    assert resp.model == "m2" and client.models[0] == "m2"


def test_client_reports_quota_exhaustion_concisely():
    client = GeminiToolsClient(api_key="k", model="m1")
    quota_error = __import__("urllib.error").error.HTTPError(
        "u", 429, "quota", {}, BytesIO(b'{"error":{"message":"quota exceeded"}}')
    )
    with patch("urllib.request.urlopen", side_effect=[quota_error]):
        with patch("time.sleep"):
            try:
                client.chat_with_tools("sys", [{"role": "user", "parts": [{"text": "x"}]}])
            except RuntimeError as exc:
                message = str(exc)
            else:
                raise AssertionError("Expected quota exhaustion")
    assert "Quota Gemini épuisé" in message
    assert "HTTP 429" not in message

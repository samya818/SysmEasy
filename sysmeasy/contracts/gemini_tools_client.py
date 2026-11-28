"""Minimal Gemini REST client with native function/tool calling support."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from sysmeasy.contracts.llm_provider import _load_dotenv, _resolve_gemini_models


@dataclass(frozen=True)
class ToolCall:
    """Single function call requested by Gemini."""

    name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class AgentTurnResponse:
    """Normalized response from one Gemini turn (text and/or tool calls)."""

    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_parts: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""


class GeminiToolsClient:
    """Lightweight Gemini REST client supporting multi-turn tool calling."""

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        if api_key is None:
            _load_dotenv()
            api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise ValueError("GEMINI_API_KEY manquante.")
        self.api_key = api_key
        self.models = [model] if model else _resolve_gemini_models(api_key)

    def chat_with_tools(
        self,
        system_prompt: str,
        contents: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        temperature: float = 0.0,
    ) -> AgentTurnResponse:
        """Send conversation contents + tool declarations and return parsed response."""
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {"temperature": temperature},
        }
        if tools:
            body["tools"] = [{"functionDeclarations": tools}]

        payload = json.dumps(body).encode("utf-8")
        last_err: Exception | None = None

        for mdl in self.models:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{urllib.parse.quote(mdl, safe='')}:generateContent"
                f"?key={urllib.parse.quote(self.api_key, safe='')}"
            )
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                return self._parse_response(data, mdl)
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code in (404, 429, 503):
                    continue
                detail = exc.read().decode("utf-8", errors="ignore")[:300]
                raise RuntimeError(f"Gemini HTTP {exc.code}: {detail}") from exc
            except Exception as exc:
                last_err = exc
                continue

        raise RuntimeError(f"Échec appel Gemini ({self.models}): {last_err}")

    @staticmethod
    def _parse_response(data: dict[str, Any], model: str) -> AgentTurnResponse:
        candidates = data.get("candidates") or []
        if not candidates:
            return AgentTurnResponse(text="", model=model)
        parts = candidates[0].get("content", {}).get("parts") or []
        texts: list[str] = []
        tool_calls: list[ToolCall] = []
        for part in parts:
            if "text" in part and part["text"]:
                texts.append(part["text"])
            if "functionCall" in part:
                fc = part["functionCall"]
                tool_calls.append(
                    ToolCall(
                        name=str(fc.get("name", "")),
                        args=dict(fc.get("args") or {}),
                    )
                )
        return AgentTurnResponse(
            text="\n".join(texts).strip(),
            tool_calls=tool_calls,
            raw_parts=parts,
            model=model,
        )

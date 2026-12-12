"""Minimal Gemini REST client with native function/tool calling support."""

from __future__ import annotations

import json
import os
import time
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


_DUMMY_THOUGHT_SIGNATURE = "skip_thought_signature_validator"


def ensure_thought_signatures(contents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a copy of the history where every model turn that calls functions carries a signature.

    Gemini 3 models reject a history whose first `functionCall` part of a turn has no
    `thoughtSignature` (HTTP 400). Real signatures are kept untouched; only turns that lost
    theirs (history built by another model, or by a retry on a fallback model) get the
    documented placeholder that skips validation.
    """
    fixed: list[dict[str, Any]] = []
    for content in contents:
        parts = content.get("parts") or []
        if content.get("role") != "model" or not any("functionCall" in p for p in parts):
            fixed.append(content)
            continue
        new_parts = [dict(p) for p in parts]
        first_call = next(p for p in new_parts if "functionCall" in p)
        if not first_call.get("thoughtSignature") and not first_call.get("thought_signature"):
            first_call["thoughtSignature"] = _DUMMY_THOUGHT_SIGNATURE
        fixed.append({**content, "parts": new_parts})
    return fixed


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
            "contents": ensure_thought_signatures(contents),
            "generationConfig": {"temperature": temperature},
        }
        if tools:
            body["tools"] = [{"functionDeclarations": tools}]

        payload = json.dumps(body).encode("utf-8")
        errors: list[str] = []

        for mdl in self.models:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{urllib.parse.quote(mdl, safe='')}:generateContent"
                f"?key={urllib.parse.quote(self.api_key, safe='')}"
            )
            for attempt in range(3):
                req = urllib.request.Request(
                    url,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=90) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    # Stay on the model that answered: switching models in the middle of a
                    # tool-calling conversation breaks the thought signatures of the history.
                    self.models = [mdl] + [m for m in self.models if m != mdl]
                    return self._parse_response(data, mdl)
                except urllib.error.HTTPError as exc:
                    detail = exc.read().decode("utf-8", errors="ignore")[:300]
                    errors.append(f"{mdl} HTTP {exc.code}: {detail}")
                    if exc.code == 429:
                        break
                    if exc.code in (500, 503) and attempt < 2:
                        time.sleep(4 * (attempt + 1))
                        continue
                    if exc.code in (404, 429, 500, 503):
                        break
                    raise RuntimeError(f"Gemini HTTP {exc.code}: {detail}") from exc
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    errors.append(f"{mdl}: {exc}")
                    if attempt < 2:
                        time.sleep(2)
                        continue
                    break

        quota_exhausted = any("HTTP 429" in error for error in errors)
        if quota_exhausted:
            raise RuntimeError(
                "Quota Gemini épuisé pour tous les modèles disponibles. "
                "Vérifiez votre plan et facturation Google Gemini, puis réessayez plus tard."
            )
        raise RuntimeError("Échec appel Gemini : " + " | ".join(errors))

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

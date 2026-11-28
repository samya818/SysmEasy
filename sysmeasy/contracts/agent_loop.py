"""Generic multi-turn tool-calling agent loop for SysmEasy v3."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from sysmeasy.contracts.gemini_tools_client import AgentTurnResponse


@dataclass(frozen=True)
class AgentLoopResult:
    """Outcome of an agent loop execution."""

    final_text: str
    contents: list[dict[str, Any]]
    waiting_for_user: bool = False
    steps_used: int = 0
    tool_trace: list[dict[str, Any]] = field(default_factory=list)


def run_agent_loop(
    client: Any,
    system_prompt: str,
    contents: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    tool_handlers: dict[str, Callable[..., Any]],
    *,
    max_steps: int = 6,
    temperature: float = 0.0,
) -> AgentLoopResult:
    """Run Gemini in a loop until it answers, asks the user, or hits max_steps."""
    history = list(contents)
    trace: list[dict[str, Any]] = []

    for step in range(1, max_steps + 1):
        resp: AgentTurnResponse = client.chat_with_tools(
            system_prompt=system_prompt,
            contents=history,
            tools=tools,
            temperature=temperature,
        )
        model_parts = resp.raw_parts or ([{"text": resp.text}] if resp.text else [])
        if model_parts:
            history.append({"role": "model", "parts": model_parts})

        if not resp.tool_calls:
            return AgentLoopResult(
                final_text=resp.text,
                contents=history,
                waiting_for_user=False,
                steps_used=step,
                tool_trace=trace,
            )

        response_parts: list[dict[str, Any]] = []
        asked_question: str | None = None

        for tc in resp.tool_calls:
            if tc.name == "ask_user":
                question = str(tc.args.get("question") or resp.text or "Pouvez-vous préciser ?")
                trace.append({"step": step, "tool": tc.name, "args": tc.args, "status": "waiting_for_user"})
                response_parts.append(
                    {
                        "functionResponse": {
                            "name": tc.name,
                            "response": {"status": "question_asked", "question": question},
                        }
                    }
                )
                asked_question = question
                continue

            handler = tool_handlers.get(tc.name)
            if handler is None:
                result: Any = {"error": f"Outil inconnu: {tc.name}"}
            else:
                try:
                    result = handler(**tc.args)
                except Exception as exc:
                    result = {"error": str(exc)}

            trace.append({"step": step, "tool": tc.name, "args": tc.args, "result": result})
            response_parts.append(
                {
                    "functionResponse": {
                        "name": tc.name,
                        "response": {"result": result},
                    }
                }
            )

        history.append({"role": "user", "parts": response_parts})

        if asked_question is not None:
            return AgentLoopResult(
                final_text=asked_question,
                contents=history,
                waiting_for_user=True,
                steps_used=step,
                tool_trace=trace,
            )

    return AgentLoopResult(
        final_text=_limit_message(trace),
        contents=history,
        waiting_for_user=False,
        steps_used=max_steps,
        tool_trace=trace,
    )


def _limit_message(trace: list[dict[str, Any]]) -> str:
    message = "Limite d'étapes atteinte sans réponse finale."
    for entry in reversed(trace):
        result = entry.get("result")
        if not isinstance(result, dict):
            continue

        errors = result.get("syntax_errors")
        if isinstance(errors, list) and errors:
            details = "; ".join(str(error)[:240] for error in errors[:3])
            return f"{message} Dernières erreurs SysML : {details}"

        error = result.get("error")
        if error:
            return f"{message} Dernière erreur outil ({entry.get('tool', 'inconnu')}) : {str(error)[:500]}"

        if entry.get("tool") == "check_sysml":
            summary = result.get("parsed_summary")
            if isinstance(summary, dict):
                counts = ", ".join(
                    f"{key}={summary[key]}"
                    for key in ("part_defs_count", "requirement_defs_count", "states_count")
                    if key in summary
                )
                if counts:
                    return f"{message} Dernier contrôle SysML : {counts}."

    return message

from sysmeasy.contracts.agent_loop import run_agent_loop
from sysmeasy.contracts.gemini_tools_client import AgentTurnResponse, ToolCall


class _FakeClient:
    def __init__(self, responses: list[AgentTurnResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def chat_with_tools(self, system_prompt, contents, tools=None, *, temperature=0.0):
        resp = self._responses[self.calls]
        self.calls += 1
        return resp


def test_agent_loop_calls_tool_then_answers():
    client = _FakeClient(
        [
            AgentTurnResponse(
                text="",
                tool_calls=[ToolCall(name="add", args={"a": 2, "b": 3})],
                raw_parts=[{"functionCall": {"name": "add", "args": {"a": 2, "b": 3}}}],
            ),
            AgentTurnResponse(
                text="Le résultat est 5.",
                tool_calls=[],
                raw_parts=[{"text": "Le résultat est 5."}],
            ),
        ]
    )
    res = run_agent_loop(
        client=client,
        system_prompt="Assistant",
        contents=[{"role": "user", "parts": [{"text": "2 + 3 ?"}]}],
        tools=[{"name": "add"}],
        tool_handlers={"add": lambda a, b: a + b},
    )
    assert res.final_text == "Le résultat est 5."
    assert res.waiting_for_user is False
    assert res.steps_used == 2
    assert res.tool_trace[0]["result"] == 5


def test_agent_loop_pauses_on_ask_user():
    client = _FakeClient(
        [
            AgentTurnResponse(
                text="",
                tool_calls=[ToolCall(name="ask_user", args={"question": "Quelle tension ?"})],
                raw_parts=[{"functionCall": {"name": "ask_user", "args": {"question": "Quelle tension ?"}}}],
            )
        ]
    )
    res = run_agent_loop(
        client=client,
        system_prompt="Assistant",
        contents=[{"role": "user", "parts": [{"text": "Crée un rover"}]}],
        tools=[{"name": "ask_user"}],
        tool_handlers={},
    )
    assert res.waiting_for_user is True
    assert res.final_text == "Quelle tension ?"
    assert res.steps_used == 1


def test_agent_loop_respects_max_steps():
    loop_resp = AgentTurnResponse(
        text="",
        tool_calls=[ToolCall(name="ping", args={})],
        raw_parts=[{"functionCall": {"name": "ping", "args": {}}}],
    )
    client = _FakeClient([loop_resp, loop_resp])
    res = run_agent_loop(
        client=client,
        system_prompt="Assistant",
        contents=[{"role": "user", "parts": [{"text": "Boucle"}]}],
        tools=[{"name": "ping"}],
        tool_handlers={"ping": lambda: "pong"},
        max_steps=2,
    )
    assert res.steps_used == 2
    assert "Limite d'étapes" in res.final_text


def test_agent_loop_reports_sysml_errors_when_max_steps_is_reached():
    loop_resp = AgentTurnResponse(
        text="",
        tool_calls=[ToolCall(name="check_sysml", args={"sysml_code": "invalid"})],
        raw_parts=[{"functionCall": {"name": "check_sysml", "args": {"sysml_code": "invalid"}}}],
    )
    client = _FakeClient([loop_resp, loop_resp])
    res = run_agent_loop(
        client=client,
        system_prompt="Assistant",
        contents=[{"role": "user", "parts": [{"text": "Crée un modèle"}]}],
        tools=[{"name": "check_sysml"}],
        tool_handlers={
            "check_sysml": lambda sysml_code: {
                "syntax_ok": False,
                "syntax_errors": ["Line 1: Missing root 'package' declaration"],
            }
        },
        max_steps=2,
    )

    assert "Limite d'étapes" in res.final_text
    assert "Line 1: Missing root 'package' declaration" in res.final_text

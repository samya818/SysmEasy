from unittest.mock import patch

from fastapi.testclient import TestClient

import server
from sysmeasy.contracts.agent_session import AgentSession
from sysmeasy.contracts.gemini_tools_client import AgentTurnResponse, ToolCall


class _MockGeminiClient:
    def __init__(self, turns):
        self._turns = list(turns)
        self.i = 0

    def chat_with_tools(self, system_prompt, contents, tools=None, *, temperature=0.0):
        r = self._turns[self.i]
        self.i += 1
        return r


def test_chat_api_clarification_and_reset():
    server.AGENT_SESSIONS.clear()
    mock_client = _MockGeminiClient(
        [
            AgentTurnResponse(
                text='{"blocking_gaps": [], "non_blocking_gaps": [], "approved_assumptions": []}',
            ),
            AgentTurnResponse(
                text="",
                tool_calls=[ToolCall(name="ask_user", args={"question": "Quelle tension nominale ?"})],
                raw_parts=[{"functionCall": {"name": "ask_user", "args": {"question": "Quelle tension nominale ?"}}}],
            )
        ]
    )
    session = AgentSession(output_dir=server.GENERATED_DIR, session_id="s-test", client=mock_client)
    server.AGENT_SESSIONS["s-test"] = session

    client = TestClient(server.app)
    resp = client.post("/api/chat", json={"session_id": "s-test", "message": "Modélise un robot"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["session_id"] == "s-test"
    assert data["waiting_for_user"] is True
    assert "tension" in data["reply_text"]

    reset_resp = client.post("/api/chat/reset", json={"session_id": "s-test"})
    assert reset_resp.status_code == 200
    assert "s-test" not in server.AGENT_SESSIONS


def test_chat_api_rejects_empty_input():
    client = TestClient(server.app)
    resp = client.post("/api/chat", json={"message": "   "})
    assert resp.status_code == 400

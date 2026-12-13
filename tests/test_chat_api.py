from unittest.mock import patch
from types import SimpleNamespace

from fastapi.testclient import TestClient

import server
from sysmeasy.contracts.agent_session import AgentSession, SessionReply, _code_hash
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


def test_chat_api_exposes_validated_sysml_code():
    server.AGENT_SESSIONS.clear()
    mock_client = _MockGeminiClient([])
    session = AgentSession(output_dir=server.GENERATED_DIR, session_id="s-export", client=mock_client)
    session.handle_message = lambda *args, **kwargs: SessionReply(
        session_id="s-export",
        reply_text="Modèle final validé.",
        waiting_for_user=False,
        sysml_code="package 'ExportTest' { part def System; }",
        model_name="ExportTest",
    )
    server.AGENT_SESSIONS["s-export"] = session

    client = TestClient(server.app)
    resp = client.post("/api/chat", json={"session_id": "s-export", "message": "Valide le modèle"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["sysml_code"] == "package 'ExportTest' { part def System; }"
    assert data["model_name"] == "ExportTest"


def test_exportable_sysml_requires_validation_and_conforming_review(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="s-eligibility")
    session.input1 = SimpleNamespace(project_name="ExportTest")
    session.sysml_code = "package 'ExportTest' { part def System; }"
    code_hash = _code_hash(session.sysml_code)
    session.last_check = {
        "code_hash": code_hash,
        "all_ok": True,
        "syntax_ok": True,
        "syntax_errors": [],
        "semantic": {"errors": []},
        "ungrounded_numeric_claims": [],
    }
    session.last_review = {"code_hash": code_hash, "verdict": "conforme"}

    assert session.exportable_sysml() == (
        session.sysml_code,
        "ExportTest",
    )

    session.last_review = {"code_hash": code_hash, "verdict": "non_conforme"}
    assert session.exportable_sysml() == (None, None)

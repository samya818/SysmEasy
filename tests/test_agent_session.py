import os
from unittest.mock import patch

from sysmeasy.contracts.agent_session import AgentSession
from sysmeasy.contracts.gemini_tools_client import AgentTurnResponse, ToolCall


class _FakeGeminiClient:
    def __init__(self, turns: list[AgentTurnResponse]) -> None:
        self._turns = list(turns)
        self.idx = 0

    def chat_with_tools(self, system_prompt, contents, tools=None, *, temperature=0.0):
        resp = self._turns[self.idx]
        self.idx += 1
        return resp


def test_session_clarification_then_dynamic_update_and_pdf(tmp_path):
    valid_sysml = """package 'DroneLivraison' {
    private import ScalarValues::*;
    requirement def REQ_01 {
        doc /* Autonomie minimale 30 min */
    }
    part def Batterie {
        attribute mass_kg : Real = 1.2;
    }
    part def Moteur {
        attribute mass_kg : Real = 0.8;
    }
    part def Drone {
        part bat : Batterie;
        part mot : Moteur;
        satisfy 'REQ-01' by Drone;
    }
}"""

    client = _FakeGeminiClient(
        [
            # Turn 1: agent asks a clarification question
            AgentTurnResponse(
                text="",
                tool_calls=[ToolCall(name="ask_user", args={"question": "Quelle est la masse maximale du colis ?"})],
                raw_parts=[{"functionCall": {"name": "ask_user", "args": {"question": "Quelle est la masse maximale du colis ?"}}}],
            ),
            # Turn 2 (after user replies): save_input1 -> check_sysml -> generate_pdf_report -> final text
            AgentTurnResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        name="save_input1",
                        args={
                            "project_name": "DroneLivraison",
                            "description": "Drone de livraison autonome.",
                            "requirements": [{"id": "REQ-01", "text": "Autonomie 30 min, colis <= 2 kg."}],
                            "components": [{"name": "Batterie", "description": "LiPo 6S"}],
                        },
                    )
                ],
                raw_parts=[{"functionCall": {"name": "save_input1", "args": {}}}],
            ),
            AgentTurnResponse(
                text="",
                tool_calls=[ToolCall(name="check_sysml", args={"sysml_code": valid_sysml})],
                raw_parts=[{"functionCall": {"name": "check_sysml", "args": {"sysml_code": valid_sysml}}}],
            ),
            AgentTurnResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        name="generate_pdf_report",
                        args={
                            "methodology": "MagicGrid",
                            "diagrams": [
                                {"type": "context_bdd", "title": "Contexte", "comment": "Vue boîte noire."},
                                {"type": "ibd", "title": "Architecture interne", "comment": "Sous-systèmes."},
                            ],
                        },
                    )
                ],
                raw_parts=[{"functionCall": {"name": "generate_pdf_report", "args": {}}}],
            ),
            AgentTurnResponse(
                text="Voici le rapport PDF v1.0 généré avec 2 diagrammes.",
                tool_calls=[],
                raw_parts=[{"text": "Voici le rapport PDF v1.0 généré avec 2 diagrammes."}],
            ),
        ]
    )

    session = AgentSession(output_dir=str(tmp_path), session_id="test123", client=client)

    r1 = session.handle_message("Je veux modéliser un drone de livraison.")
    assert r1.waiting_for_user is True
    assert "masse maximale" in r1.reply_text
    assert r1.pdf_filename is None

    def _fake_render(l2, plan, out_dir, raw_prompt=""):
        return [
            {"type": d.type, "title": d.title, "comment": d.comment, "img_url": "", "img_path": ""}
            for d in plan.diagrams
        ]

    with patch("sysmeasy.contracts.agent_session.render_selected_diagrams", side_effect=_fake_render):
        r2 = session.handle_message("2 kg maximum.")

    assert r2.waiting_for_user is False
    assert r2.input1_version == "1.0"
    assert r2.pdf_filename is not None
    assert os.path.isfile(os.path.join(str(tmp_path), r2.pdf_filename))


def test_session_rejects_more_than_4_diagrams(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="t4", client=_FakeGeminiClient([]))
    session._tool_save_input1("Test", "Desc", [{"id": "REQ-01", "text": "R1"}])
    session._tool_check_sysml("package 'Test' {\n    doc /* ok */\n}")
    bad = session._tool_generate_pdf_report(
        "MagicGrid",
        [{"type": "ibd", "title": f"D{i}", "comment": "c"} for i in range(5)],
    )
    assert bad["ok"] is False
    assert "2 et 4" in bad["error"]


def test_check_sysml_does_not_flag_part_def_as_missing_colon(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="part-def", client=_FakeGeminiClient([]))
    valid_sysml = """package 'VisionSort-X1' {
    part def InfeedConveyor {
        attribute power_w : Real = 100.0;
    }
    part def VisionUnit {
        attribute power_w : Real = 200.0;
    }
    part def SystemContext {
        part infeed : InfeedConveyor;
    }
}"""

    valid_result = session._tool_check_sysml(valid_sysml)
    assert valid_result["syntax_ok"] is True
    assert valid_result["syntax_errors"] == []

    invalid_sysml = valid_sysml.replace(
        "part infeed : InfeedConveyor;",
        "part infeed InfeedConveyor;",
    )
    invalid_result = session._tool_check_sysml(invalid_sysml)
    assert invalid_result["syntax_ok"] is False
    assert any("manque ':'" in error for error in invalid_result["syntax_errors"])


def test_session_syncs_physics_and_rejects_empty_stm(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="sync1", client=_FakeGeminiClient([]))
    session._tool_save_input1(
        "FillCapMachine",
        "Machine de remplissage.",
        [{"id": "REQ-01", "text": "Masse <= 400 kg"}],
        [{"name": "UniteRemplissage", "description": "Doseur"}],
    )
    sysml_no_stm = """package 'FillCapMachine' {
    private import ScalarValues::*;
    part def UniteRemplissage {
        attribute mass_kg : Real = 150.0;
        attribute power_w : Real = 1200.0;
    }
    part def StationBouchage {
        attribute mass_kg : Real = 225.0;
        attribute power_w : Real = 1650.0;
    }
}"""
    chk = session._tool_check_sysml(sysml_no_stm)
    assert chk["parsed_summary"]["part_defs_count"] == 2
    assert chk["parsed_summary"]["states_count"] == 0

    phys = session._tool_compute_physics(
        [
            {"name": "UniteRemplissage", "mass_kg": 150.0, "power_w": 1200.0},
            {"name": "StationBouchage", "mass_kg": 225.0, "power_w": 1650.0},
        ]
    )
    assert phys["total_mass_kg"] == 375.0
    assert phys["total_power_w"] == 2850.0
    assert len(session.last_physics["components"]) == 2

    res_bad_stm = session._tool_generate_pdf_report(
        "MagicGrid",
        [
            {"type": "context_bdd", "title": "Contexte", "comment": "Vue 0"},
            {"type": "stm", "title": "Modes", "comment": "États"},
        ],
    )
    assert res_bad_stm["ok"] is False
    assert "state def" in res_bad_stm["error"]

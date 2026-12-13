import os
from unittest.mock import patch

from sysmeasy.contracts.agent_session import AgentSession
from sysmeasy.contracts.gemini_tools_client import AgentTurnResponse, ToolCall

NO_GAPS = '{"blocking_gaps": [], "non_blocking_gaps": [], "approved_assumptions": []}'

VALID_SYSML = """package 'DroneLivraison' {
    private import ScalarValues::*;
    port def PowerPort;
    requirement def REQ_01 {
        doc /* Autonomie 30 min, colis <= 2 kg. */
    }
    part def Batterie {
        out port p_out : PowerPort;
    }
    part def Moteur {
        in port p_in : PowerPort;
    }
    part def Drone {
        part bat : Batterie;
        part mot : Moteur;
        connect bat.p_out to mot.p_in;
    }
    part drone : Drone;
    requirement req01 : REQ_01;
    satisfy req01 by drone;
}"""


class _FakeGeminiClient:
    def __init__(self, turns: list[AgentTurnResponse]) -> None:
        self._turns = list(turns)
        self.idx = 0
        self.prompts: list[str] = []

    def chat_with_tools(self, system_prompt, contents, tools=None, *, temperature=0.0):
        self.prompts.append(system_prompt)
        resp = self._turns[self.idx]
        self.idx += 1
        return resp


def _call(name, **args):
    return AgentTurnResponse(text="", tool_calls=[ToolCall(name=name, args=args)],
                             raw_parts=[{"functionCall": {"name": name, "args": args}}])


def _text(t):
    return AgentTurnResponse(text=t, raw_parts=[{"text": t}])


def _fake_render(l2, plan, out_dir, raw_prompt=""):
    return [
        {"type": d.type, "title": d.title, "comment": d.comment, "img_url": "", "img_path": "", "render_error": "test"}
        for d in plan.diagrams
    ]


def test_multi_agent_flow_question_then_model_review_and_pdf(tmp_path):
    client = _FakeGeminiClient([
        _text(NO_GAPS),
        _call("ask_user", question="Quelle est la masse maximale du colis ?"),
        # second user message
        _call("run_elicitation"),
        _call("save_input1", project_name="DroneLivraison", description="Drone de livraison autonome.",
              requirements=[{"id": "REQ-01", "text": "Autonomie 30 min, colis <= 2 kg."}],
              components=[{"name": "Batterie", "description": "LiPo"}, {"name": "Moteur", "description": "Propulsion"}]),
        _text("Input1 enregistré."),
        _call("run_modeler"),
        _call("check_sysml", sysml_code=VALID_SYSML),
        _text("Modèle accepté."),
        _call("run_reviewer"),
        _call("submit_review", verdict="conforme", issues=[]),
        _text("Revue terminée."),
        _call("generate_pdf_report", methodology="MagicGrid", diagrams=[
            {"type": "context_bdd", "title": "Hiérarchie", "comment": "Système et sous-systèmes."},
            {"type": "ibd", "title": "Architecture interne", "comment": "Flux."},
            {"type": "req", "title": "Exigences", "comment": "Traçabilité."},
        ]),
        _text("Rapport v1.0 généré avec 3 vues."),
    ])
    session = AgentSession(output_dir=str(tmp_path), session_id="test123", client=client)

    r1 = session.handle_message("Je veux modéliser un drone de livraison.")
    assert r1.waiting_for_user is True
    assert "masse maximale" in r1.reply_text

    with patch("sysmeasy.contracts.agent_session.render_selected_diagrams", side_effect=_fake_render):
        r2 = session.handle_message("2 kg maximum.")

    assert r2.waiting_for_user is False
    assert r2.input1_version == "1.0"
    assert session.input1.clarifications == ["2 kg maximum."]
    assert r2.pdf_filename is not None
    assert os.path.isfile(os.path.join(str(tmp_path), r2.pdf_filename))
    by_tool = {t["tool"]: t for t in r2.tool_trace}
    assert by_tool["check_sysml"]["target"] == "Agent 4 (vérificateur)"
    assert by_tool["check_sysml"]["verifier"] is True and by_tool["check_sysml"]["depth"] == 1
    assert "syntaxe OK" in by_tool["check_sysml"]["detail"]
    assert by_tool["run_reviewer"]["target"] == "Agent 6 (revue)"
    assert "conforme" in by_tool["run_reviewer"]["detail"]
    assert by_tool["generate_pdf_report"]["verifier"] is True
    agents = {t["agent"] for t in r2.tool_trace}
    assert {"Agent 7 (orchestrateur)", "Agent 2 (élicitation)", "Agent 3 (modélisation)", "Agent 6 (revue)"} <= agents
    assert any("Agent 3" in p for p in client.prompts) and any("Agent 6" in p for p in client.prompts)


def test_pdf_refused_until_review_is_conforme(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="gate", client=_FakeGeminiClient([]))
    session._tool_save_input1("Drone", "Desc", [{"id": "REQ-01", "text": "R1"}],
                              [{"name": "Batterie"}, {"name": "Moteur"}])
    assert session._tool_check_sysml(VALID_SYSML)["all_ok"] is True
    diagrams = [{"type": "context_bdd", "title": "a", "comment": "c"}, {"type": "ibd", "title": "b", "comment": "c"}]
    res = session._tool_generate_pdf_report("MagicGrid", diagrams)
    assert res["ok"] is False and "Agent 6" in res["error"]

    session.record_review({"verdict": "non_conforme", "issues": [{"element": "Drone", "problem": "x", "fix": "y"}]})
    res = session._tool_generate_pdf_report("MagicGrid", diagrams)
    assert res["ok"] is False and "non conforme" in res["error"]


def test_pdf_refused_when_model_has_semantic_errors(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="sem", client=_FakeGeminiClient([]))
    session._tool_save_input1("Drone", "Desc", [{"id": "REQ-01", "text": "R1"}], [{"name": "Batterie"}, {"name": "Moteur"}])
    broken = VALID_SYSML.replace("connect bat.p_out to mot.p_in;", "")
    chk = session._tool_check_sysml(broken)
    assert chk["all_ok"] is False
    assert "IBD-ISOLATED" in {e["code"] for e in chk["semantic"]["errors"]}
    session.record_review({"verdict": "conforme", "issues": []})
    res = session._tool_generate_pdf_report("MagicGrid", [
        {"type": "context_bdd", "title": "a", "comment": "c"}, {"type": "req", "title": "b", "comment": "c"}])
    assert res["ok"] is False and "IBD-ISOLATED" in res["error"]


def test_flow_trace_shows_refusals_with_rule_codes(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="flow", client=_FakeGeminiClient([]))
    session._tool_save_input1("Drone", "Desc", [{"id": "REQ-01", "text": "R1"}], [{"name": "Batterie"}, {"name": "Moteur"}])
    broken = VALID_SYSML.replace("connect bat.p_out to mot.p_in;", "")
    check = session._logged("Agent 3 (modélisation)", "check_sysml", session._tool_check_sysml)
    check(sysml_code=broken)
    pdf = session._logged("Agent 7 (orchestrateur)", "generate_pdf_report", session._tool_generate_pdf_report)
    pdf(methodology="MagicGrid", diagrams=[
        {"type": "context_bdd", "title": "a", "comment": "c"}, {"type": "req", "title": "b", "comment": "c"}])
    chk, gate = session._trace_log
    assert chk["ok"] is False and "IBD-ISOLATED" in chk["codes"]
    assert gate["ok"] is False and gate["detail"].startswith("REFUSÉ")


def test_modeler_cycles_are_capped_by_code(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="cap", client=_FakeGeminiClient([]))
    session._modeler_runs = session.MAX_MODELER_RUNS_PER_MESSAGE
    res = session._run_modeler_limited()
    assert res["ok"] is False and "Limite" in res["error"]


def test_gap_review_pauses_chat_and_records_only_user_approved_assumptions(tmp_path):
    approval = "Je ne connais pas la puissance; j'autorise une hypothèse explicitement marquée."
    client = _FakeGeminiClient([
        _text(
            '{"blocking_gaps":[{"topic":"Puissance nominale","reason":"Elle est nécessaire au bilan énergétique demandé.",'
            '"question":"Quelle est la puissance nominale ?","source_evidence":"Faire un bilan énergétique."}],'
            '"non_blocking_gaps":[],"approved_assumptions":[]}'
        ),
        _text(
            '{"blocking_gaps":[],"non_blocking_gaps":[],"approved_assumptions":[{"assumption":"Puissance proposée à titre d’hypothèse.",'
            '"user_approval_quote":"' + approval + '"}]}'
        ),
        _call("run_elicitation"),
        _call("save_input1", project_name="MachineTest", description="Machine sous test.",
              requirements=[{"id": "REQ-01", "text": "Communiquer avec la machine."}]),
        _text("ok"),
        _text("Contrat enregistré avec l’hypothèse explicitée."),
    ])
    session = AgentSession(output_dir=str(tmp_path), session_id="gap-review", client=client)

    first = session.handle_message("La machine doit communiquer avec le système de test. Faire un bilan énergétique.")
    assert first.waiting_for_user is True
    assert "Puissance nominale" in first.reply_text
    assert session.input1 is None

    second = session.handle_message(approval)
    assert second.waiting_for_user is False
    assert second.input1_version == "1.0"
    assert session.input1.assumptions == [f"Puissance proposée à titre d’hypothèse. (accord utilisateur : « {approval} »)"]
    assert session.input1.clarifications == [approval]


def test_elicitation_can_ask_for_missing_information(tmp_path):
    client = _FakeGeminiClient([
        _text(NO_GAPS),
        _call("run_elicitation"),
        _call("request_clarification", questions=["Quelle est la course du vérin ?"]),
        _text("Information manquante."),
        _call("ask_user", question="Quelle est la course du vérin ?"),
    ])
    session = AgentSession(output_dir=str(tmp_path), session_id="elic", client=client)
    reply = session.handle_message("Un vérin ouvre une trappe.")
    assert reply.waiting_for_user is True
    assert session.input1 is None
    elic = next(t for t in reply.tool_trace if t["tool"] == "run_elicitation")
    assert elic["status"] == "needs_user"


def test_save_input1_preserves_arbitrages_and_assumptions(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="audit-input1", client=_FakeGeminiClient([]))
    ambiguities = ["Puissance nominale non spécifiée dans la source."]
    assumptions = ["La puissance de 1200 W est une hypothèse à valider."]
    session._approved_assumptions = assumptions
    result = session._tool_save_input1(
        "MachineTest", "Machine sous test.",
        [{"id": "REQ-01", "text": "Communiquer avec la machine sous test."}],
        [{"name": "MachineSousTest", "description": "Machine communiquée."}],
        ambiguities=ambiguities,
    )
    assert result["ok"] is True
    assert session.input1.ambiguities == ambiguities
    assert session.input1.assumptions == assumptions


def test_save_input1_never_deadlocks_on_reworded_assumptions(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="no-deadlock", client=_FakeGeminiClient([]))
    approved = "Frein requis au démarrage. (accord utilisateur : « oui »)"
    session._approved_assumptions = [approved]
    result = session._tool_save_input1(
        "Vehicule", "Gestion de l'alimentation.",
        [{"id": "REQ-01", "text": "Démarrer le véhicule."}],
        assumptions=["Le frein doit être appuyé pour démarrer.", "Batterie 12 V."],
    )
    assert result["ok"] is True
    assert session.input1.assumptions == [approved]
    assert result["ignored_assumptions"] == ["Le frein doit être appuyé pour démarrer.", "Batterie 12 V."]


def test_session_rejects_more_than_4_diagrams(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="t4", client=_FakeGeminiClient([]))
    session._tool_save_input1("Test", "Desc", [{"id": "REQ-01", "text": "R1"}])
    bad = session._tool_generate_pdf_report("MagicGrid", [{"type": "ibd", "title": f"D{i}", "comment": "c"} for i in range(5)])
    assert bad["ok"] is False
    assert "1 et 4" in bad["error"]
    none = session._tool_generate_pdf_report("MagicGrid", [])
    assert none["ok"] is False


def test_check_sysml_flags_missing_colon(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="part-def", client=_FakeGeminiClient([]))
    session._tool_save_input1("Drone", "Desc", [{"id": "REQ-01", "text": "R1"}], [{"name": "Batterie"}, {"name": "Moteur"}])
    assert session._tool_check_sysml(VALID_SYSML)["syntax_ok"] is True
    invalid = session._tool_check_sysml(VALID_SYSML.replace("part bat : Batterie;", "part bat Batterie;"))
    assert invalid["syntax_ok"] is False
    assert any("manque ':'" in e for e in invalid["syntax_errors"])


def test_physics_unknown_value_stays_unknown(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="phys", client=_FakeGeminiClient([]))
    res = session._tool_compute_physics([{"name": "A", "mass_kg": 150.0, "power_w": 1200.0}, {"name": "B", "mass_kg": 225.0}])
    assert res["status"] == "incomplet"
    assert res["total_mass_kg"] is None and res["total_power_w"] is None
    assert res["missing"] == ["B.power_w"]
    full = session._tool_compute_physics([{"name": "A", "mass_kg": 150.0, "power_w": 1200.0}, {"name": "B", "mass_kg": 225.0, "power_w": 1650.0}])
    assert full["total_mass_kg"] == 375.0 and full["total_power_w"] == 2850.0


def test_stm_view_requires_transitions(tmp_path):
    session = AgentSession(output_dir=str(tmp_path), session_id="stm", client=_FakeGeminiClient([]))
    session._tool_save_input1("Drone", "Desc", [{"id": "REQ-01", "text": "R1"}], [{"name": "Batterie"}, {"name": "Moteur"}])
    with_states = VALID_SYSML.replace("satisfy req01 by drone;", "satisfy req01 by drone;\n    state def Modes { state Repos; state Vol; }")
    session._tool_check_sysml(with_states)
    res = session._tool_validate_diagram("stm")
    assert res["ok"] is False and "transitions" in res["reason"]


def test_run_modeler_reports_available_views(tmp_path):
    from sysmeasy.agents.modeler import run_modeler

    code = """package WorkflowSys {
    requirement def REQ_01 { doc /* Run step one then step two. */ }
    part def Controller;
    part ctrl : Controller;
    requirement req01 : REQ_01;
    satisfy req01 by ctrl;
    action def RunWorkflow {
        action step1;
        action step2;
        first step1 then step2;
    }
}"""
    client = _FakeGeminiClient([
        _call("check_sysml", sysml_code=code),
        _text("ok"),
    ])
    session = AgentSession(output_dir=str(tmp_path), session_id="views", client=client)
    session._tool_save_input1("WorkflowSys", "Desc", [{"id": "REQ-01", "text": "R1"}])
    res = run_modeler(session)
    assert res["ok"] is True
    assert "act" in res["available_views"]
    assert "req" in res["available_views"]
    assert "general" in res["available_views"]

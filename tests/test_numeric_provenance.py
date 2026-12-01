from unittest.mock import patch

from sysmeasy.contracts.agent_session import AgentSession


_SYSML_WITH_NUMBERS = """package 'MachineTest' {
    part def MachineSousTest {
        attribute mass_kg : Real = 150.0;
        attribute power_w : Real = 1200.0;
    }
}"""


def _session(tmp_path, assumptions=None):
    session = AgentSession(output_dir=str(tmp_path), session_id="numeric-provenance")
    session._source_specification = "La machine sous test communique avec le système."
    session._specification_review_complete = True
    session._approved_assumptions = assumptions or []
    session._tool_save_input1(
        "MachineTest",
        "La machine sous test communique avec le système.",
        [{"id": "REQ-01", "text": "Communiquer avec la machine sous test."}],
        [{"name": "MachineSousTest", "description": "Machine testée."}],
    )
    return session


def test_check_sysml_marks_unsupported_numeric_claims(tmp_path):
    session = _session(tmp_path)

    result = session._tool_check_sysml(_SYSML_WITH_NUMBERS)
    negative_result = session._tool_check_sysml(_SYSML_WITH_NUMBERS.replace("150.0", "-150.0"))

    assert result["syntax_ok"] is True
    assert result["grounding_ok"] is False
    assert {
        (claim["component"], claim["attribute"], claim["value"])
        for claim in result["ungrounded_numeric_claims"]
    } == {
        ("MachineSousTest", "mass_kg", "150.0"),
        ("MachineSousTest", "power_w", "1200.0"),
    }
    assert any(
        claim["attribute"] == "mass_kg" and claim["value"] == "-150.0"
        for claim in negative_result["ungrounded_numeric_claims"]
    )


def test_explicitly_approved_assumptions_allow_values_without_source_evidence(tmp_path):
    session = _session(
        tmp_path,
        assumptions=[
            "MachineSousTest.mass_kg = 150.0 kg, hypothèse explicitement approuvée.",
            "MachineSousTest.power_w = 1200.0 W, hypothèse explicitement approuvée.",
        ],
    )

    result = session._tool_check_sysml(_SYSML_WITH_NUMBERS)

    assert result["grounding_ok"] is True
    assert result["ungrounded_numeric_claims"] == []


def test_source_supported_numeric_values_pass_the_grounding_check(tmp_path):
    session = _session(tmp_path)
    session._source_specification = (
        "Machine sous test : masse 150.0 kg et puissance 1200.0 W."
    )

    result = session._tool_check_sysml(_SYSML_WITH_NUMBERS)

    assert result["grounding_ok"] is True
    assert result["ungrounded_numeric_claims"] == []


def test_pdf_generation_refuses_unsupported_numeric_claims(tmp_path):
    session = _session(tmp_path)
    session._tool_check_sysml(_SYSML_WITH_NUMBERS)

    with (
        patch(
            "sysmeasy.contracts.agent_session.render_selected_diagrams",
            return_value=[],
        ) as render,
        patch("report_generator.generate_dynamic_pdf_report") as generate,
    ):
        result = session._tool_generate_pdf_report(
            "MagicGrid",
            [
                {"type": "context_bdd", "title": "Contexte", "comment": "Contexte système."},
                {"type": "uc", "title": "Cas d'utilisation", "comment": "Services."},
            ],
        )

    assert result["ok"] is False
    assert "Valeur non justifiée : MachineSousTest.mass_kg = 150.0" in result["error"]
    render.assert_not_called()
    generate.assert_not_called()


def test_model_cannot_self_approve_an_assumption(tmp_path):
    session = _session(tmp_path)

    result = session._tool_save_input1(
        "MachineTest",
        "La machine sous test communique avec le système.",
        [{"id": "REQ-01", "text": "Communiquer avec la machine sous test."}],
        [{"name": "MachineSousTest", "description": "Machine testée."}],
        assumptions=["MachineSousTest.mass_kg = 150.0 kg, hypothèse."],
    )

    assert result["ok"] is False
    assert "accord utilisateur" in result["error"]

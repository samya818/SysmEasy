from types import SimpleNamespace

from sysmeasy.methodology.diagram_renderer import build_plantuml_source


def _render_sysml(sysml_code: str, diagram_type: str) -> str:
    return build_plantuml_source(SimpleNamespace(sysml_code=sysml_code), diagram_type)


def test_structural_views_hide_budgets_the_model_does_not_declare():
    sysml_code = """package 'MachineTest' {
    part def MachineSousTest {
    }
    part def UniteControle {
    }
}"""

    ibd = _render_sysml(sysml_code, "ibd")
    bdd = _render_sysml(sysml_code, "context_bdd")
    parameters = _render_sysml(sysml_code, "par")

    for view in (ibd, bdd):
        assert "non spécifiée" not in view.lower()
        assert " kg" not in view and " W" not in view
    assert "non spécifiée" in parameters.lower()
    assert "0.00 kg" not in parameters
    assert "0.0 W" not in parameters


def test_budget_values_shown_once_the_model_declares_one():
    sysml_code = """package 'MachineTest' {
    part def MachineSousTest { attribute mass_kg : Real = 12.5; }
    part def UniteControle { }
}"""
    ibd = _render_sysml(sysml_code, "ibd")
    assert "12.5 kg" in ibd
    assert "masse non spécifiée" in ibd


def test_renderer_preserves_explicit_zero_values():
    sysml_code = """package 'MachineTest' {
    part def MachineSousTest {
        attribute mass_kg : Real = 0.0;
        attribute power_w : Real = 0.0;
    }
}"""

    ibd = _render_sysml(sysml_code, "ibd")
    parameters = _render_sysml(sysml_code, "par")

    assert "0.0 kg" in ibd
    assert "0.0 W" in ibd
    assert "0.00 kg" in parameters
    assert "0.0 W" in parameters


def test_renderer_shows_a_supported_value_without_fabricating_the_other():
    sysml_code = """package 'MachineTest' {
    part def MachineSousTest {
        attribute mass_kg : Real = 12.5;
    }
}"""

    ibd = _render_sysml(sysml_code, "ibd")

    assert "12.5 kg" in ibd
    assert "non spécifiée" in ibd.lower()
    assert "0.0 W" not in ibd


WHEEL = """package 'Wheel' {
    part def WheelHubAssembly; part def WheelAssembly; part def Tire; part def TireBead;
    part def Wheel; part def TireMountingRim; part def LugBoltJoint; part def Hub;
    abstract part def Vehicle;
    part def Car :> Vehicle { ref part driver : Person; }
    part def Person;
    connection def PressureSeat { end bead : TireBead[1]; end mountingRim : TireMountingRim[1]; }
    part wheelHubAssembly : WheelHubAssembly {
        part wheel : WheelAssembly[1] {
            part t : Tire[1] { part bead : TireBead[2]; }
            part w : Wheel[1] { part rim : TireMountingRim[2]; }
            connection : PressureSeat connect bead references t.bead to mountingRim references w.rim;
        }
        part lugBoltJoints : LugBoltJoint[0..5];
        part hub : Hub[1];
        connect lugBoltJoints to hub;
    }
}"""


def test_general_view_shows_nesting_multiplicities_typing_and_specialization():
    view = _render_sysml(WHEEL, "general")
    assert "<<part def>>" in view and "<<part>>" in view
    assert '"wheel : WheelAssembly[1]"' in view
    assert '"0..5"' in view and '"2"' in view
    assert "..|>" in view  # usage typed by its definition
    assert "--|>" in view  # Car specializes Vehicle
    assert "o--" in view  # ref part / connection ends
    assert "PressureSeat" in view and "-[thickness=3]-" in view
    assert "non spécifiée" not in view


def test_bdd_derives_composition_from_usage_trees():
    view = _render_sysml(WHEEL, "context_bdd")
    assert '"0..5"' in view and ": lugBoltJoints" in view
    assert ": wheel" in view and ": bead" in view


def test_stm_view_reads_shorthand_transitions_and_state_behaviours():
    code = """package P {
    attribute def StartSig;
    part def Server {
        port requestPort;
        state behaviour {
            entry; then off;
            state off;
            accept StartSig via requestPort then on;
            state on { entry action selfTest; do action providePower; }
            accept after 5 [SI::min] then off;
        }
    }
}"""
    view = _render_sysml(code, "stm")
    assert "StartSig via requestPort" in view
    assert "after 5 [SI::min]" in view
    assert "entry / selfTest" in view and "do / providePower" in view
    assert "[*] -->" in view


def test_act_view_draws_decisions_loops_params_and_flows():
    code = """package P {
    action def ChargeBattery {
        in item level : Real;
        first start;
        then merge again;
        then action monitor : Monitor { out charge : Real; }
        then decide;
            if monitor.charge < 100 then add;
            if monitor.charge >= 100 then stop;
        action add : Add;
        then again;
        action stop : Stop;
        then done;
        flow from monitor.charge to add.charge;
    }
    action def Compute { in xs : Real; for i in 1..10 { perform action step : Step; then assign x := step.y; } }
}"""
    view = _render_sysml(code, "act")
    assert "<<choice>>" in view
    assert "[monitor.charge < 100]" in view
    assert "<<entryPoint>>" in view
    assert "-[dashed]->" in view
    assert "for i in 1..10" in view and "assign x := step.y" in view
    assert "--> [*]" in view


def test_seq_view_orders_messages_by_events():
    code = """package P {
    occurrence def PubSub {
        part producer[1] { event occurrence pubSrc; }
        message pub of Publish from producer.pubSrc to server.pubTgt;
        part server[1] { event occurrence subTgt; then event occurrence pubTgt; then event occurrence delSrc; }
        message sub of Subscribe from consumer.subSrc to server.subTgt;
        message del of Deliver from server.delSrc to consumer.delTgt;
        part consumer[1] { event occurrence subSrc; then event occurrence delTgt; }
    }
}"""
    view = _render_sysml(code, "seq")
    order = [view.index(f"{m} : ") for m in ("sub", "pub", "del")]
    assert order == sorted(order)


def test_general_view_hides_trace_requirement_usages():
    code = """package P {
    requirement def REQ_01 { doc /* Keep level below limit. */ }
    requirement req01 : REQ_01;
    part def Controller { attribute level : Real; }
    part ctrl : Controller;
    satisfy req01 by ctrl;
}"""
    general = _render_sysml(code, "general")
    assert "REQ_01" not in general
    assert "req01" not in general
    assert "<<part def>>" in general and "<<part>>" in general
    req = _render_sysml(code, "req")
    assert "REQ-01" in req and "<<satisfy>>" in req


def test_act_uses_only_model_actions_and_never_invents_from_requirements():
    code = """package P {
    requirement def REQ_01 { doc /* Exigence purement textuelle sans action. */ }
    part def Controller;
    part ctrl : Controller;
    requirement req01 : REQ_01;
    satisfy req01 by ctrl;
}"""
    act = _render_sysml(code, "act")
    assert "REQ_01" not in act
    assert "Exigence purement textuelle" not in act
    assert "Aucun enchaînement d'actions" in act


def test_stm_and_par_never_invent_missing_states_or_budgets():
    code = """package P {
    part def ModuleA;
    part a : ModuleA;
}"""
    stm = _render_sysml(code, "stm")
    assert "Aucune machine à états" in stm
    par = _render_sysml(code, "par")
    assert "Somme mass_kg = non spécifiée" in par
    assert "Somme power_w = non spécifiée" in par


def test_render_plantuml_to_png_writes_no_placeholder_on_failure(tmp_path):
    from unittest.mock import patch
    from urllib.error import URLError

    from sysmeasy.methodology.diagram_renderer import render_plantuml_to_png

    out = tmp_path / "fail.png"
    with patch("sysmeasy.methodology.diagram_renderer.urllib.request.urlopen", side_effect=URLError("offline")):
        ok, msg = render_plantuml_to_png("@startuml\nclass A\n@enduml", str(out))
    assert ok is False
    assert "Rendu du diagramme impossible" in msg
    assert not out.exists()

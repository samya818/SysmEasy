from types import SimpleNamespace

from sysmeasy.methodology.diagram_renderer import build_plantuml_source


def _render_sysml(sysml_code: str, diagram_type: str) -> str:
    return build_plantuml_source(SimpleNamespace(sysml_code=sysml_code), diagram_type)


def test_ibd_and_parameter_views_show_missing_values_as_unspecified():
    sysml_code = """package 'MachineTest' {
    part def MachineSousTest {
    }
    part def UniteControle {
    }
}"""

    ibd = _render_sysml(sysml_code, "ibd")
    parameters = _render_sysml(sysml_code, "par")

    assert "non spécifiée" in ibd.lower()
    assert "non spécifiée" in parameters.lower()
    assert "0.0 kg" not in ibd
    assert "0.0 W" not in ibd
    assert "0.00 kg" not in parameters
    assert "0.0 W" not in parameters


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

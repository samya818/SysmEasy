"""Tests for Motte-methodology LLM diagram selector and minimalist PDF renderer."""

import json
from pathlib import Path

from sysmeasy.contracts.llm_provider import LLMResponse
from sysmeasy.livrable2_pipeline import run_livrable2_pipeline
from sysmeasy.methodology import render_selected_diagrams, select_diagrams


class _MockDiagramLLM:
    def complete(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> LLMResponse:
        assert "MagicGrid" in system_prompt
        assert "HarmonySE" in system_prompt
        return LLMResponse(
            content=json.dumps({
                "methodology": "HarmonySE",
                "diagrams": [
                    {"type": "context_bdd", "title": "Contexte", "comment": "Vue globale du système."},
                    {"type": "ibd", "title": "Architecture", "comment": "Flux entre composants."},
                    {"type": "stm", "title": "Modes", "comment": "États et transitions."},
                ],
            }),
            model="mock-llm",
        )


def test_llm_provider_decides_diagrams_using_motte_rules(tmp_path: Path):
    prompt = (
        '### Cahier des charges — "SmartValve"\n'
        "- Objectif : Réguler un débit hydraulique.\n"
        "- REQ-01 : pression max <= 10 bar.\n"
        "- Capteur pression : 0.5 kg, 5 W.\n"
        "- Actionneur vanne : 2.0 kg, 25 W.\n"
    )
    res = run_livrable2_pipeline(prompt)
    plan = select_diagrams(res, prompt, provider=_MockDiagramLLM())
    assert plan.methodology == "HarmonySE"
    assert [d.type for d in plan.diagrams] == ["context_bdd", "ibd", "stm"]

    rendered = render_selected_diagrams(res, plan, str(tmp_path), raw_prompt=prompt)
    assert len(rendered) == 3
    assert all(Path(d["img_path"]).is_file() for d in rendered)


def test_llm_plan_may_contain_one_view():
    from sysmeasy.methodology.diagram_selector import _parse_llm_plan

    plan = _parse_llm_plan(json.dumps({
        "methodology": "MagicGrid",
        "diagrams": [{
            "type": "act",
            "title": "Flux principal",
            "comment": "Vue unique de l'enchaînement.",
        }],
    }))

    assert plan is not None
    assert [diagram.type for diagram in plan.diagrams] == ["act"]


def test_explicit_single_view_request_is_respected_by_fallback():
    from sysmeasy.methodology.diagram_selector import _heuristic_motte_plan

    res = run_livrable2_pipeline(
        "Génère un seul diagramme complet pour un système avec plusieurs composants."
    )
    plan = _heuristic_motte_plan(res, "Génère une seule vue détaillée.")

    assert len(plan.diagrams) == 1


def test_offline_fallback_chooses_relevant_views_without_modes_or_with_budgets(tmp_path: Path):
    from tests.test_agribot_pipeline import AGRIBOT_PROMPT

    res = run_livrable2_pipeline(AGRIBOT_PROMPT)
    plan = select_diagrams(res, AGRIBOT_PROMPT, provider=None)
    types = [d.type for d in plan.diagrams]
    assert 2 <= len(types) <= 4
    assert "context_bdd" in types
    assert "ibd" in types
    assert "par" in types  # AgriBot has mass + power + autonomy budgets


def test_agrowing_s2_excludes_editorial_sections_and_extracts_connections():
    agrowing = (
        '### Cahier des charges — Drone Agricole "AgroWing S2"\n'
        "- **Objectif** : Cartographier des parcelles agricoles par imagerie multispectrale.\n"
        "- **Propulsion et énergie** : Puissance maximale des moteurs en montée : 650 W, batterie LiPo 22,2 V / 10 000 mAh (222 Wh).\n"
        "- **Charge utile et capteurs** : Caméra multispectrale + LiDAR léger.\n"
        "- **Navigation et communication** : Contrôleur de vol + GNSS + télémétrie radio.\n"
        "- **Contraintes et environnement** : MTOW <= 2.8 kg, autonomie minimale de 35 minutes.\n"
    )
    res = run_livrable2_pipeline(agrowing)
    labels = [c["label"].lower() for c in res.components]
    assert not any("objectif" in l for l in labels)
    assert not any("contraintes" in l for l in labels)
    assert len(res.components) == 3
    assert len(res.connections) >= 2
    assert res.total_mass_kg == 2.8
    assert any("crête" in w for w in res.soft_warnings)
    assert any(r["unit"] == "kg" and r["numerical_val"] == 2.8 for r in res.requirements)


def test_plantuml_source_and_png_rendering(tmp_path):
    from sysmeasy.methodology.diagram_renderer import build_plantuml_source, render_plantuml_to_png

    prompt = (
        '### Cahier des charges — "SmartValve"\n'
        "- Objectif : Réguler un débit hydraulique.\n"
        "- REQ-01 : pression max <= 10 bar.\n"
        "- Capteur pression : 0.5 kg, 5 W.\n"
        "- Actionneur vanne : 2.0 kg, 25 W.\n"
    )
    res = run_livrable2_pipeline(prompt)
    for dtype in ("context_bdd", "ibd", "stm", "act", "par"):
        puml = build_plantuml_source(res, dtype, raw_prompt=prompt)
        assert puml.startswith("@startuml")
        assert puml.endswith("@enduml")

    out_png = tmp_path / "smartvalve_ibd.png"
    ibd_puml = build_plantuml_source(res, "ibd", raw_prompt=prompt)
    render_plantuml_to_png(ibd_puml, str(out_png))
    assert out_png.is_file()
    assert out_png.read_bytes().startswith(b"\x89PNG")


def test_pdf_report_embeds_sysml_code_below_each_diagram(tmp_path):
    import fitz
    from report_generator import generate_dynamic_pdf_report

    pdf_path = tmp_path / "report.pdf"
    canonical = {
        "title": "SmartValve",
        "conops": "Réguler un débit hydraulique.",
        "sysml_code": "package 'SmartValve' {\n    part def ValveActuator {\n        attribute mass_kg : Real = 2.0;\n    }\n}",
        "metier": {"alerts": []},
        "diagrams": [
            {"type": "context_bdd", "title": "Contexte", "comment": "Vue globale."},
            {"type": "ibd", "title": "Architecture", "comment": "Vue interne."},
        ],
    }
    generate_dynamic_pdf_report(canonical, str(pdf_path), doc_name="SmartValve")
    assert pdf_path.is_file()

    doc = fitz.open(str(pdf_path))
    full_text = "\n".join(page.get_text() for page in doc)
    doc.close()
    assert full_text.count("Code SysML v2 associé") == 2
    assert "part def ValveActuator" in full_text


def test_selector_returns_unique_valid_types_bounded_and_single_view():
    from sysmeasy.methodology.diagram_selector import VALID_DIAGRAM_TYPES, _parse_llm_plan

    plan = _parse_llm_plan(json.dumps({
        "methodology": "MagicGrid",
        "diagrams": [
            {"type": "act", "title": "Flux", "comment": "Enchaînement."},
            {"type": "act", "title": "Doublon", "comment": "Redondant."},
            {"type": "invalid_type", "title": "Invalide", "comment": "Ignoré."},
            {"type": "req", "title": "Exigences", "comment": "Traçabilité."},
            {"type": "ibd", "title": "Interne", "comment": "Connexions."},
            {"type": "stm", "title": "États", "comment": "Modes."},
            {"type": "par", "title": "Budgets", "comment": "Paramètres."},
        ],
    }))
    assert plan is not None
    types = [d.type for d in plan.diagrams]
    assert 1 <= len(types) <= 4
    assert len(types) == len(set(types))
    assert all(t in VALID_DIAGRAM_TYPES for t in types)
    assert types == ["act", "req", "ibd", "stm"]

    single = _parse_llm_plan(json.dumps({
        "methodology": "MagicGrid",
        "diagrams": [
            {"type": "act", "title": "Vue unique", "comment": "Génère un seul diagramme complet, lisible et détaillé."}
        ],
    }))
    assert single is not None
    assert len(single.diagrams) == 1
    assert single.diagrams[0].type in VALID_DIAGRAM_TYPES





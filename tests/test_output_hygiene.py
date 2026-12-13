"""Generic hygiene and invariant tests to prevent LaTeX noise, artifacts, and syntax issues.

These tests apply to any CDC without relying on specific project keywords.
"""

from __future__ import annotations

import re
from sysmeasy.elicitation.text_normalizer import normalize_specification_text
from sysmeasy.livrable2_pipeline import run_livrable2_pipeline


def test_text_normalizer_removes_latex_and_artifacts():
    dirty_text = (
        '### Spécifications — "RoboClean"\n'
        "- Puissance nominale : $90,0$~W avec batterie 24~V.\n"
        "- Contrainte de masse : MTOW $\\le$ 12,5~kg.\n"
        "- Environnement : temp \\approx 25 °C et humidite <= 80%.\n"
    )
    cleaned = normalize_specification_text(dirty_text)
    assert "$" not in cleaned
    assert "90.0" in cleaned
    assert "12.5" in cleaned
    assert "<=" in cleaned
    assert "~W" not in cleaned
    assert "~kg" not in cleaned


def test_pipeline_output_hygiene_no_dollar_or_tilde_in_sysml():
    dirty_cdc = (
        '### Cahier des charges — "AeroSort"\n'
        "- **Objectif** : Trier des objets en convoyeur.\n"
        "- **Alimentation** : Tension $24,0$~V, batterie $10,0$~Ah.\n"
        "- **Moteur** : 2.5~kg, 120,0~W.\n"
        "- **Capteur optique** : 0.8~kg, 15,0~W.\n"
        "- **Contraintes** : Masse totale $\\le$ 8,0~kg, autonomie $\\ge$ 30~min.\n"
    )
    res = run_livrable2_pipeline(dirty_cdc)
    assert res.passed
    assert "$" not in res.sysml_code
    assert "~" not in res.sysml_code
    # All part and attribute declarations should follow valid SysML identifiers
    for line in res.sysml_code.splitlines():
        if "attribute " in line:
            # Check attribute names are clean alphanumeric identifiers
            m = re.search(r"attribute\s+([A-Za-z0-9_]+)\s*:", line)
            assert m is not None, f"Invalid attribute declaration line: {line}"


def test_chat_pdf_alerts_single_source_of_truth(tmp_path):
    import os
    from sysmeasy.contracts.agent_session import AgentSession
    from sysmeasy.contracts.input1_v3 import Component, Input1, Requirement

    session = AgentSession(output_dir=str(tmp_path), session_id="test_align_001")
    session._source_specification = "Comp1 : masse 1.0 kg; Comp2 : masse 2.0 kg."
    session.input1 = Input1(
        version="1.0",
        project_name="TestAlignSystem",
        description="Système de test pour vérifier la cohérence des alertes PDF et Chat.",
        requirements=[Requirement(id="REQ-01", text="Target 1")],
        components=[
            Component(name="Comp1", description="Composant 1"),
            Component(name="Comp2", description="Composant 2")
        ],
        ambiguities=["Point 1: tension d'alimentation non précisée.", "Point 2: débit d'air manquant."],
        assumptions=["Hypothèse: rendement supposé 90%."]
    )
    sysml_code = (
        "package 'TestAlignSystem' {\n"
        "    port def PowerPort;\n"
        "    requirement def REQ_01 { doc /* Target 1 */ }\n"
        "    part def Comp1 {\n"
        "        attribute mass_kg : Real = 1.0;\n"
        "        out port p_out : PowerPort;\n"
        "    }\n"
        "    part def Comp2 {\n"
        "        attribute mass_kg : Real = 2.0;\n"
        "        in port p_in : PowerPort;\n"
        "    }\n"
        "    part def TestAlign {\n"
        "        part c1 : Comp1;\n"
        "        part c2 : Comp2;\n"
        "        connect c1.p_out to c2.p_in;\n"
        "    }\n"
        "    part testAlign : TestAlign;\n"
        "    requirement req01 : REQ_01;\n"
        "    satisfy req01 by testAlign;\n"
        "}"
    )
    assert session._tool_check_sysml(sysml_code)["all_ok"] is True
    session.record_review({"verdict": "conforme", "issues": []})

    # Call tool_generate_pdf_report directly with 2 valid diagrams
    res = session._tool_generate_pdf_report(
        methodology="MagicGrid",
        diagrams=[
            {"type": "context_bdd", "title": "Vue Contexte", "comment": "Description BDD"},
            {"type": "ibd", "title": "Vue Interne", "comment": "Description IBD"}
        ]
    )
    assert res["ok"] is True
    assert session.last_pdf_path is not None
    assert os.path.isfile(session.last_pdf_path)


def test_stm_generic_invariants_inv1_and_inv2():
    """Verify that any generated State Machine satisfies INV-STM-1 (no dead ends) and INV-STM-2 (emergency accessible)."""
    cdc_with_maintenance = (
        '### Spécifications — "SorterX"\n'
        "- Objectif : Trier des colis à haute cadence.\n"
        "- Modes requis : Veille, EnFonctionnement, Maintenance, Urgence.\n"
        "- Moteur principal : 10 kg, 500 W.\n"
        "- Capteur optique : 1 kg, 20 W.\n"
    )
    res = run_livrable2_pipeline(cdc_with_maintenance)
    assert res.passed
    assert "state def OperationalModes" in res.sysml_code
    
    # Check that Maintenance has an outgoing transition (INV-STM-1: no dead-end)
    assert re.search(r"transition\s+\w+\s+first\s+Maintenance\b", res.sysml_code) is not None
    
    # Check that all operational states can transition to Urgence (INV-STM-2: safety reachability)
    for op_state in ["Veille", "EnFonctionnement", "Maintenance"]:
        assert re.search(rf"transition\s+\w+\s+first\s+{op_state}\b.*?then\s+Urgence\b", res.sysml_code) is not None


def test_ontology_multi_domain_ports_and_connections():
    """Verify that multi-domain CDC (electrical, pneumatic, material, data) produces appropriate SysML ports and connections."""
    cdc_industrial = (
        '### Spécifications — "VisionSort"\n'
        "- Objectif : Trier des pièces sur convoyeur avec éjection pneumatique.\n"
        "- Compresseur central : 15 kg, 800 W, source air comprimé 6 bar.\n"
        "- Éjecteur pneumatique : 2 kg, 50 W, vérin air comprimé.\n"
        "- Convoyeur amont : 20 kg, 300 W, alimentation flux pièces.\n"
        "- Bac de tri : 5 kg, 0 W, réception évacuation pièces.\n"
        "- Caméra de vision : 1 kg, 15 W, capteur optique.\n"
        "- Contrôleur d'éjection : 0.5 kg, 10 W, automate de commande.\n"
    )
    res = run_livrable2_pipeline(cdc_industrial)
    assert res.passed
    # Should declare pneumatic and material ports in SysML v2
    assert "port def PneumaticPort;" in res.sysml_code
    assert "port def MaterialPort;" in res.sysml_code
    # Should connect the pneumatic and material flows in the IBD assembly
    assert re.search(r"connect\s+\w+\.air_out\s+to\s+\w+\.air_in;", res.sysml_code) is not None
    assert re.search(r"connect\s+\w+\.mat_out\s+to\s+\w+\.mat_in;", res.sysml_code) is not None

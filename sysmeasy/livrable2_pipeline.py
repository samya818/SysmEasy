"""Clean, simplified Livrable 2 pipeline (Agents 1 to 6, no M0-M6/graph bloat).

Follows the exact 6-step architecture from Livrable 2:
  Agent 1: Isolate spec -> extract ConOps, requirements, components
  Agent 2: Flag ambiguities / missing data -> build INPUT 1
  Agent 3: Render SysML v2 model (part def, port, requirement def, satisfy)
  Agent 4: Validate SysML v2 syntax
  Agent 5: Consultative Python physics check (mass, power, autonomy -> SOFT_WARNING)
  Agent 6: Verify satisfy recall >= 95% and generate eBOM table
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sysmeasy.contracts.llm_provider import detect_env_llm_provider
from sysmeasy.elicitation.nl_parser import (
    _isolate_specification_section,
    _slugify_part_name,
    _to_float,
    parse_cdc_to_input1,
)
from sysmeasy.generation.llm_repair import repair_sysml_syntax
from sysmeasy.validation.antlr_compiler import check_sysml_syntax
from sysmeasy.verification.sysml_model import parse_model


@dataclass(frozen=True)
class Livrable2Result:
    """Consolidated output of the Livrable 2 pipeline."""

    project_name: str
    conops: str
    requirements: list[dict[str, Any]]
    components: list[dict[str, Any]]
    ebom: list[dict[str, Any]]
    sysml_code: str
    syntax_ok: bool
    syntax_errors: list[str]
    total_mass_kg: float
    total_power_w: float
    autonomy_min: float | None
    soft_warnings: list[str]
    ambiguities: list[str]
    satisfy_recall_pct: float
    passed: bool
    traceability: list[dict[str, str]] = field(default_factory=list)
    connections: list[dict[str, str]] = field(default_factory=list)
    repair_attempts: int = 1
    semantic_completed: bool = False


def _extract_conops(spec_text: str, project_name: str) -> str:
    for line in spec_text.splitlines():
        clean = line.replace("**", "").strip(" -•#\t")
        if not clean or clean.lower().startswith("cahier des charges"):
            continue
        if clean.lower().startswith("objectif"):
            return clean.split(":", 1)[-1].strip()
        if len(clean) > 25 and not clean.upper().startswith("REQ-"):
            return clean[:240]
    return f"Modélisation système de {project_name}."


def _domain_to_port_def(domain: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]", "", str(domain or "Signal")).capitalize()
    return f"{clean}Port" if not clean.endswith("Port") else clean


def _requirement_technical_id(raw_id: str) -> str:
    """Convert a human requirement label into a resolvable SysML identifier."""
    clean = re.sub(r"[^A-Za-z0-9]", "", str(raw_id or "REQ"))
    match = re.fullmatch(r"(?i)REQ([0-9]+)", clean)
    if match:
        return f"REQ_{int(match.group(1)):02d}"
    clean = re.sub(r"^[^A-Za-z_]+", "", clean)
    return clean or "REQ_01"


def _requirement_usage_name(raw_id: str) -> str:
    technical_id = _requirement_technical_id(raw_id)
    return re.sub(r"_([0-9]+)$", r"\1", technical_id).lower()


def _extract_states_for_sysml(conops: str, spec_text: str) -> tuple[list[str], list[str]]:
    """Extract operational modes/states from spec text generically.
    
    Identifies common system state archetypes (rest, init, nominal, delivery/processing,
    maintenance/calibration, return, safety/fault) across multiple industrial domains.
    """
    text = f"{conops} {spec_text}".lower()
    candidates = [
        ("Veille", ["veille", "arrêt", "arret", "standby", "au sol", "repos", "idle"]),
        ("Initialisation", ["pré-vol", "pre-vol", "initialisation", "démarrage", "demarrage", "boot", "prevol", "calibr"]),
        ("EnFonctionnement", ["en vol", "croisière", "nominal", "mission", "projection", "travail", "marche", "tri", "envol", "run"]),
        ("OperationSpecifique", ["livraison", "dépôt", "depot", "colis", "drop", "dépose", "traitement", "ejection", "tri"]),
        ("Maintenance", ["maintenance", "entretien", "revision", "service"]),
        ("Evitement", ["évitement", "evitement", "obstacle", "contournement"]),
        ("RetourBase", ["retour", "base", "rtl", "arret_cycle"]),
        ("Urgence", ["urgence", "surchauffe", "défaut", "defaut", "perte", "panne", "emergency", "stop", "securite"]),
        ("Recharge", ["recharge", "charge", "rechargement", "charging"]),
    ]
    # Preserve domain-specific naming if explicitly mentioned (e.g., PreVol vs Initialisation, EnVol vs EnFonctionnement)
    states: list[str] = []
    for name, kws in candidates:
        if any(k in text for k in kws):
            # If the spec uses specific aerospace terms like PreVol or EnVol, honor them for backward compatibility
            if name == "Initialisation" and any(k in text for k in ["pré-vol", "pre-vol", "prevol"]):
                states.append("PreVol")
            elif name == "EnFonctionnement" and any(k in text for k in ["en vol", "envol", "vol"]):
                states.append("EnVol")
            elif name == "OperationSpecifique" and any(k in text for k in ["livraison", "colis"]):
                states.append("Livraison")
            else:
                states.append(name)

    if len(states) < 2:
        return [], []
    guards = ["init_ok", "mission_active", "traitement_ok", "anomalie_critique", "retour_ok", "arret_urgence"]
    return states, guards


def _render_livrable2_sysml(
    project_name: str,
    conops: str,
    requirements: list[dict[str, Any]],
    components: list[dict[str, Any]],
    connections: list[dict[str, str]] | None = None,
    physics_params: dict[str, Any] | None = None,
    spec_text: str = "",
) -> str:
    lines = [
        f"package '{project_name}' {{",
        "    private import ScalarValues::*;",
        "",
        f"    doc /* {conops.replace('*/', '')} */",
        "",
    ]

    # Declare port defs explicitly for every domain used by components
    domains = sorted({
        _domain_to_port_def(p.get("domain", "Signal"))
        for comp in components
        for p in comp.get("ports", [])
    })
    for pdef in domains:
        lines.append(f"    port def {pdef};")
    if domains:
        lines.append("")

    for req in requirements:
        requirement_def = _requirement_technical_id(req["id"])
        requirement_usage = _requirement_usage_name(req["id"])
        lines.extend([
            f"    requirement def {requirement_def} {{",
            f"        doc /* {req['name']}: {req['target']} */",
            f"        attribute targetValue : Real = {req['numerical_val']};",
            f"        attribute unit : String = \"{req['unit']}\";",
            "    }",
            f"    requirement {requirement_usage} : {requirement_def};",
        ])
    lines.append("")

    for comp in components:
        lines.extend([
            f"    part def {comp['name']} {{",
            f"        attribute mass_kg : Real = {comp['mass_kg']};",
            f"        attribute power_w : Real = {comp['power_w']};",
        ])
        for port in comp.get("ports", []):
            pdef = _domain_to_port_def(port.get("domain", "Signal"))
            lines.append(f"        {port['direction']} port {port['name']} : {pdef};")
        lines.append("    }")
    lines.append("")

    # Explicit battery/power parameters in SysML when provided (no hidden magic numbers)
    params = physics_params or {}
    if params.get("bus_voltage_v") and params.get("battery_capacity_ah"):
        lines.extend([
            "    part def PowerBudget {",
            f"        attribute bus_voltage_v : Real = {float(params['bus_voltage_v'])};",
            f"        attribute battery_capacity_ah : Real = {float(params['battery_capacity_ah'])};",
            f"        attribute dod : Real = {float(params.get('dod', 0.85))};",
            "    }",
            "",
        ])

    # State machine in SysML v2 when operational modes are present in the spec
    states, guards = _extract_states_for_sysml(conops, spec_text)
    if states:
        lines.append("    state def OperationalModes {")
        for st in states:
            lines.append(f"        state {st};")

        # Invariants génériques MBSE (Livrable 2, Choix 1, 10 & 12) :
        # S_initial : premier état (Veille ou Arret)
        initial_state = states[0]
        # S_safety : état d'urgence ou de repli sécurisé s'il existe
        safety_states = [s for s in states if any(k in s.lower() for k in ("urgence", "fault", "defaut", "securite", "emergency"))]
        safety_state = safety_states[0] if safety_states else None

        transitions_added: set[str] = set()

        # 1. Chaîne nominale de cycle de vie (s_i -> s_{i+1})
        for i in range(len(states) - 1):
            src, dst = states[i], states[i + 1]
            if src == safety_state:
                continue
            t_name = f"{src}_to_{dst}"
            g = guards[i % len(guards)]
            lines.append(f"        transition {t_name} first {src} accept {g} then {dst};")
            transitions_added.add(src)

        # 2. INV-STM-1 : Vivacité (aucun état orphelin sans sortie)
        # Tout état sans transition sortante boucle vers l'état initial (fin de cycle ou reprise)
        for st in states:
            if st != initial_state and st not in transitions_added:
                t_name = f"{st}_to_{initial_state}"
                lines.append(f"        transition {t_name} first {st} accept reset_ou_fin then {initial_state};")
                transitions_added.add(st)

        # 3. INV-STM-2 : Sûreté universelle
        # L'arrêt ou mise en sécurité doit être accessible depuis tous les états opérationnels
        if safety_state:
            for st in states:
                if st != safety_state:
                    t_safe = f"{st}_to_{safety_state}"
                    lines.append(f"        transition {t_safe} first {st} accept anomalie_critique then {safety_state};")

        lines.append("    }")
        lines.append("")

    # Root assembly with explicit `connect` links between matching out -> in ports
    root_name = _slugify_part_name(project_name) + "System"
    comp_by_name = {c["name"]: c for c in components}
    lines.append(f"    part def {root_name} {{")
    for comp in components:
        lines.append(f"        part {comp['name'].lower()} : {comp['name']};")

    # Connexions explicites depuis connections[] (IBD : power_out→power_in, data_out→data_in)
    rendered_connects: set[str] = set()
    for cn in (connections or []):
        src = comp_by_name.get(cn.get("from", ""))
        dst = comp_by_name.get(cn.get("to", ""))
        if not src or not dst or src["name"] == dst["name"]:
            continue
        dom = cn.get("domain", "")
        src_port = next((p["name"] for p in src.get("ports", []) if p.get("direction") == "out" and (not dom or p.get("domain") == dom)), None)
        dst_port = next((p["name"] for p in dst.get("ports", []) if p.get("direction") == "in" and (not dom or p.get("domain") == dom)), None)
        if src_port and dst_port:
            key = f"{src['name'].lower()}.{src_port}->{dst['name'].lower()}.{dst_port}"
            if key not in rendered_connects:
                lines.append(f"        connect {src['name'].lower()}.{src_port} to {dst['name'].lower()}.{dst_port};")
                rendered_connects.add(key)

    # Connexions IBD complémentaires pour tous les domaines de l'ontologie (matching out -> in)
    domains_with_ports = {p.get("domain") for comp in components for p in comp.get("ports", []) if p.get("domain")}
    for dom in domains_with_ports:
        dom_sources = [c for c in components if any(p.get("direction") == "out" and p.get("domain") == dom for p in c.get("ports", []))]
        dom_sinks = [c for c in components if any(p.get("direction") == "in" and p.get("domain") == dom for p in c.get("ports", []))]
        if dom_sources and dom_sinks:
            src = dom_sources[0]
            src_port = next((p["name"] for p in src.get("ports", []) if p.get("direction") == "out" and p.get("domain") == dom), None)
            for sink in dom_sinks:
                if sink["name"] == src["name"]:
                    continue
                dst_port = next((p["name"] for p in sink.get("ports", []) if p.get("direction") == "in" and p.get("domain") == dom), None)
                if src_port and dst_port:
                    key = f"{src['name'].lower()}.{src_port}->{sink['name'].lower()}.{dst_port}"
                    if key not in rendered_connects:
                        lines.append(f"        connect {src['name'].lower()}.{src_port} to {sink['name'].lower()}.{dst_port};")
                        rendered_connects.add(key)

    lines.append("    }")
    lines.append("")

    # Top-level system instance & satisfy links (no self-reference inside part def)
    lines.append(f"    part system : {root_name};")
    for req in requirements:
        requirement_usage = _requirement_usage_name(req["id"])
        lines.append(f"    satisfy {requirement_usage} by system;")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _compute_satisfy_recall(sysml_code: str, requirements: list[dict[str, Any]]) -> float:
    if not requirements:
        return 100.0
    satisfied_ids = {req for req, _target in parse_model(sysml_code).satisfies}
    satisfied = sum(1 for r in requirements if r["id"] in satisfied_ids)
    return round((satisfied / len(requirements)) * 100.0, 1)


def run_livrable2_pipeline(prompt: str, *, strict_llm: bool = False, override_gemini_key: str | None = None) -> Livrable2Result:
    """Execute the clean 6-agent Livrable 2 flow on any raw specification prompt."""
    spec_text = _isolate_specification_section(prompt)
    envelope = parse_cdc_to_input1(prompt, strict_llm=strict_llm, override_gemini_key=override_gemini_key)
    content = envelope["content"]

    project_name: str = content["project_name"]
    requirements: list[dict[str, Any]] = content["requirements"]
    components: list[dict[str, Any]] = content["components"]
    ambiguities: list[str] = list(content.get("ambiguities", []))
    params = content.get("physics_params", {})

    conops = content.get("conops") or _extract_conops(spec_text, project_name)
    connections: list[dict[str, str]] = list(content.get("connections", []))

    # Agent 3: Render SysML v2 with explicit port defs, connect, state def, PowerBudget & satisfy links
    sysml_code = _render_livrable2_sysml(
        project_name,
        conops,
        requirements,
        components,
        connections=connections,
        physics_params=params,
        spec_text=spec_text,
    )

    # Agent 4: Deterministic syntax validation with active LLM repair loop (Choice 1 & 10)
    syntax_ok, syntax_errors = check_sysml_syntax(sysml_code)
    provider = detect_env_llm_provider(override_gemini_key=override_gemini_key)
    repair_attempts = 1
    if not syntax_ok and provider is not None:
        for attempt in range(2, 4):  # max 2 tentatives de réparation
            repair_attempts = attempt
            repaired = repair_sysml_syntax(
                sysml_code,
                syntax_errors,
                provider,
                project_name=project_name,
                conops=conops,
                components=components,
                requirements=requirements,
            )
            ok_rep, err_rep = check_sysml_syntax(repaired)
            if ok_rep:
                sysml_code = repaired
                syntax_ok, syntax_errors = ok_rep, err_rep
                break
            elif attempt == 3:
                syntax_errors.append(
                    "Arrêt lucide Orchestrateur : persistance d'anomalies de syntaxe après 2 essais de réparation LLM."
                )

    # Agent 5: Physics check (only when physical parameters are explicitly provided)
    total_mass = round(sum(float(c.get("mass_kg", 0.0)) for c in components), 2)
    total_power = round(sum(float(c.get("power_w", 0.0)) for c in components), 2)
    soft_warnings: list[str] = []

    # REQ masse : distinguer charge utile (colis, ex: ≤ 3 kg = REQ-01) et masse totale système (drone+colis, ex: ≤ 8 kg)
    # La règle : alerte uniquement si masse_totale_système > seuil_système (pas si masse_drone > seuil_colis)
    # Heuristique : un seuil "masse totale / MTOW" est identifié par le mot MTOW ou "totale" dans sa cible,
    # ou par l'absence d'un autre seuil de masse plus grand (limite colis < limite système).
    all_mass_reqs = [
        r for r in requirements
        if r["unit"] == "kg" and r["numerical_val"] > 0 and r.get("comparator") in ("<=", "==")
    ]
    # Un seuil est "système" si sa cible contient MTOW/masse totale, ou s'il est le plus grand seuil kg
    system_mass_limit: float = 8.0  # valeur par défaut SkyDeliver si non précisée
    payload_mass_limit: float | None = None
    if all_mass_reqs:
        # Chercher un seuil système explicite (MTOW, masse totale, système)
        mtow_reqs = [r for r in all_mass_reqs if any(k in r["target"].lower() for k in ("mtow", "totale", "système", "systeme", "total mass"))]
        payload_reqs = [r for r in all_mass_reqs if any(k in r["target"].lower() for k in ("colis", "charge utile", "payload", "utile"))]
        if mtow_reqs:
            system_mass_limit = max(r["numerical_val"] for r in mtow_reqs)
            if payload_reqs:
                payload_mass_limit = min(r["numerical_val"] for r in payload_reqs)
        elif len(all_mass_reqs) == 1:
            # Un seul seuil de masse : c'est le MTOW/système
            system_mass_limit = all_mass_reqs[0]["numerical_val"]
        else:
            # Plusieurs seuils sans mot-clé MTOW : le plus grand = système, le plus petit = charge utile
            vals = sorted(r["numerical_val"] for r in all_mass_reqs)
            system_mass_limit = vals[-1]
            if len(vals) >= 2:
                payload_mass_limit = vals[0]
    if total_mass == 0.0 and system_mass_limit is not None:
        total_mass = round(float(system_mass_limit), 2)
        ambiguities.append(
            f"Masse totale système (drone+colis) estimée à {total_mass:.2f} kg ; "
            "répartition par sous-système non chiffrée dans le CDC."
        )
    elif total_mass > system_mass_limit:
        soft_warnings.append(
            f"Masse totale (drone+colis) ({total_mass:.2f} kg) > limite système ({system_mass_limit:.2f} kg). "
            f"Note : la limite charge utile ({payload_mass_limit:.1f} kg) concerne uniquement le colis (REQ-01)."
            if payload_mass_limit else
            f"Masse totale (drone+colis) ({total_mass:.2f} kg) > limite système ({system_mass_limit:.2f} kg)."
        )
    # Pas d'alerte si masse_drone seule > payload_mass_limit (3 kg = contrainte colis seulement)

    # Autonomie : formule cahier P = k × (m_drone + m_colis)^1.5 si k disponible, sinon formule standard
    autonomy_min: float | None = None
    bus_v = params.get("bus_voltage_v")
    cap_ah = params.get("battery_capacity_ah")
    k_factor = params.get("k_power_factor")
    payload_mass = float(params.get("payload_mass_kg", 3.0))  # colis max (défaut 3 kg)

    if bus_v is not None and cap_ah is not None and float(bus_v) > 0 and float(cap_ah) > 0:
        dod = float(params.get("dod", 0.85))
        usable_wh = float(bus_v) * float(cap_ah) * dod

        if k_factor is not None and float(k_factor) > 0 and total_mass > 0.0:
            # Formule cahier SkyDeliver : P = k × (m_drone + m_colis)^1.5
            drone_mass = total_mass  # masse des composants = masse à vide drone
            total_flying_mass = drone_mass + payload_mass
            effective_power = round(float(k_factor) * (total_flying_mass ** 1.5), 2)
            ambiguities.append(
                f"Autonomie calculée avec P = k×(m_drone+m_colis)^1.5 "
                f"(k={k_factor}, m_drone={drone_mass:.2f} kg, m_colis={payload_mass:.1f} kg → P={effective_power:.1f} W). "
                "Hypothèse : rendement η non spécifié dans le CDC — valeur par défaut η=1 appliquée."
            )
        elif total_power > 0.0:
            effective_power = total_power
        else:
            effective_power = 0.0

        if effective_power > 0.0:
            autonomy_min = round((usable_wh / effective_power) * 60.0, 1)
            min_auto = next((r["numerical_val"] for r in requirements if r["unit"] == "min" and r["numerical_val"] > 0), None)
            if min_auto is not None and autonomy_min < min_auto:
                is_peak = any(k in spec_text.lower() for k in ["puissance maximale", "puissance max", "crête", "pointe", "en montée"])
                if is_peak:
                    soft_warnings.append(
                        f"À puissance crête ({effective_power:.0f} W), autonomie = {autonomy_min:.1f} min (< {min_auto:.1f} min). "
                        "Préciser la consommation moyenne nominale dans le CDC."
                    )
                else:
                    soft_warnings.append(
                        f"Autonomie calculée ({autonomy_min:.1f} min) < exigence ({min_auto:.1f} min). Envisager une source d'énergie supérieure."
                    )
        else:
            autonomy_min = None

    # Agent 6 (couverture) : une exigence non satisfaite est signalée, jamais complétée en silence.
    root_name = _slugify_part_name(project_name) + "System"
    recall_pct = _compute_satisfy_recall(sysml_code, requirements)
    semantic_completed = False
    satisfied_ids = {req for req, _target in parse_model(sysml_code).satisfies}
    for r in requirements:
        if r["id"] not in satisfied_ids:
            soft_warnings.append(f"{r['id']} n'est satisfaite par aucun élément du modèle (lien satisfy manquant).")

    ebom = [
        {
            "repere": f"CMP-{idx:02d}",
            "name": c.get("label", c["name"]),
            "category": c["category"],
            "qty": 1,
            "mass_kg": c["mass_kg"],
            "power_w": c["power_w"],
        }
        for idx, c in enumerate(components, start=1)
    ]

    traceability = [
        {
            "id": r["id"],
            "name": r["name"],
            "target": r["target"],
            "satisfied_by": root_name,
            "expr": f"{r['comparator']} {r['numerical_val']} {r['unit']}" if r["numerical_val"] > 0 and r["unit"] != "spec" else (r["target"][:75] or "Spécification qualitative"),
        }
        for r in requirements
    ]

    passed = syntax_ok and recall_pct >= 95.0
    return Livrable2Result(
        project_name=project_name,
        conops=conops,
        requirements=requirements,
        components=components,
        ebom=ebom,
        sysml_code=sysml_code,
        syntax_ok=syntax_ok,
        syntax_errors=syntax_errors,
        total_mass_kg=total_mass,
        total_power_w=total_power,
        autonomy_min=autonomy_min,
        soft_warnings=soft_warnings,
        ambiguities=ambiguities,
        satisfy_recall_pct=recall_pct,
        passed=passed,
        traceability=traceability,
        connections=connections,
        repair_attempts=repair_attempts,
        semantic_completed=semantic_completed,
    )

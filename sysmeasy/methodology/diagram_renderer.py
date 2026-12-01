"""PlantUML diagram renderer derived strictly from parsed SysML v2 code (single source of truth).

Every view is built from `sysml_code` only (via `sysmeasy.verification.sysml_model`), so a
diagram never shows an element that is absent from the model. Views:

- `context_bdd` : Block Definition Diagram, hierarchy system -> subsystems (composition).
- `req` / `uc`  : Requirement Diagram, every `requirement def` with its text and `satisfy` links.
- `ibd`         : Internal Block Diagram, part usages, their ports and every `connect`.
- `stm`         : State Machine, states, initial state and transitions with their triggers.
- `act`         : Activity, built from `action def` successions (never from requirement text).
- `par`         : budgets read from `mass_kg` / `power_w` attributes (unknown stays unknown).

Rendering uses Kroki, then the public PlantUML server. If both fail, no image is written
and the failure is reported to the caller (no placeholder image).
"""

from __future__ import annotations

import logging
import os
import re
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass, field
from typing import Any

from sysmeasy.livrable2_pipeline import Livrable2Result
from sysmeasy.methodology.diagram_selector import DiagramPlan, DiagramSpec
from sysmeasy.verification.sysml_model import SysMLModel, parse_model

logger = logging.getLogger(__name__)

_KROKI_URL = "https://kroki.io/plantuml/png"
_PLANTUML_URL = "https://www.plantuml.com/plantuml/png"
_PLANTUML_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"

_THEME_HEADER = """\
skinparam shadowing false
skinparam roundcorner 8
skinparam backgroundColor #F8FAFC
skinparam defaultFontName SansSerif
skinparam defaultFontSize 12
skinparam ArrowColor #2563EB
skinparam ArrowThickness 1.4
skinparam rectangle {
  BackgroundColor #FFFFFF
  BorderColor #3B82F6
  FontColor #0F172A
}
skinparam component {
  BackgroundColor #FFFFFF
  BorderColor #3B82F6
  FontColor #0F172A
}
skinparam package {
  BackgroundColor #FFFFFF
  BorderColor #1E3A8A
  FontColor #1E3A8A
}
skinparam state {
  BackgroundColor #EFF6FF
  BorderColor #2563EB
  FontColor #0F172A
}
skinparam note {
  BackgroundColor #FFFBEB
  BorderColor #F59E0B
  FontColor #78350F
}"""


@dataclass
class ParsedSysML:
    """Flat view of the model used by the agent tools and the renderer."""

    project_name: str = "System"
    doc_text: str = ""
    port_defs: list[str] = field(default_factory=list)
    requirements: list[dict[str, str]] = field(default_factory=list)
    parts: list[dict[str, Any]] = field(default_factory=list)  # leaf part defs (no sub-parts)
    power_budget: dict[str, float] = field(default_factory=dict)
    states: list[str] = field(default_factory=list)
    transitions: list[tuple[str, str, str]] = field(default_factory=list)  # (src, trigger, dst)
    connections: list[tuple[str, str, str, str]] = field(default_factory=list)
    satisfies: list[tuple[str, str]] = field(default_factory=list)
    part_instances: dict[str, str] = field(default_factory=dict)
    model: SysMLModel = field(default_factory=SysMLModel)


def _number(raw: str | None) -> float | None:
    if raw is None:
        return None
    m = re.match(r"\s*([-+]?\d+(?:\.\d+)?)", raw)
    return float(m.group(1)) if m else None


def parse_sysml_code(sysml_code: str) -> ParsedSysML:
    model = parse_model(sysml_code)
    parsed = ParsedSysML(model=model)
    parsed.project_name = model.package or "System"
    parsed.doc_text = model.doc
    parsed.port_defs = list(model.port_defs)
    parsed.requirements = [{"id": rid, "doc": doc or rid, "val": "", "unit": ""} for rid, doc in model.requirements.items()]
    for pdef in model.part_defs.values():
        if pdef.name == "PowerBudget":
            for k, v in pdef.attributes.items():
                if (num := _number(v)) is not None:
                    parsed.power_budget[k] = num
            continue
        if pdef.parts:
            parsed.part_instances.update(pdef.parts)
            parsed.connections.extend(pdef.connections)
            continue
        parsed.parts.append({
            "name": pdef.name,
            "mass_kg": _number(pdef.attributes.get("mass_kg")),
            "power_w": _number(pdef.attributes.get("power_w")),
            "ports": [{"direction": p.direction, "name": p.name, "type": p.type} for p in pdef.ports.values()],
        })
    for sm in model.state_machines:
        parsed.states.extend(sm.states)
        parsed.transitions.extend(sm.transitions)
    parsed.satisfies = list(model.satisfies)
    return parsed


def extract_sysml_slice(sysml_code: str, diagram_type: str) -> str:
    """Return the SysML v2 text relevant to a view (shown under the diagram in the PDF)."""
    if not sysml_code.strip():
        return ""

    def blocks(header: str) -> list[str]:
        out = []
        for m in re.finditer(header + r"\s+('[^']+'|\w+)\s*\{", sysml_code):
            depth, k = 0, m.end() - 1
            for k in range(m.end() - 1, len(sysml_code)):
                if sysml_code[k] == "{":
                    depth += 1
                elif sysml_code[k] == "}":
                    depth -= 1
                    if depth == 0:
                        break
            out.append(sysml_code[m.start():k + 1].strip())
        return out

    satisfy_lines = re.findall(r"^\s*(satisfy\s+[^;]+;)", sysml_code, re.MULTILINE)
    if diagram_type == "stm":
        found = blocks(r"\bstate\s+def")
        return "\n\n".join(found) if found else "// Aucun bloc state def dans ce modèle."
    if diagram_type == "act":
        found = blocks(r"\baction\s+def")
        return "\n\n".join(found) if found else "// Aucun bloc action def dans ce modèle."
    if diagram_type in ("req", "uc"):
        found = blocks(r"\brequirement\s+def") + [s.strip() for s in satisfy_lines]
        return "\n\n".join(found) if found else "// Aucune requirement def dans ce modèle."
    if diagram_type == "par":
        found = blocks(r"\bpart\s+def\s+(?=PowerBudget)")
        return "\n\n".join(found) if found else sysml_code
    if diagram_type in ("context_bdd", "ibd"):
        pdefs = re.findall(r"^\s*(port\s+def\s+\w+\s*;)", sysml_code, re.MULTILINE)
        found = pdefs + blocks(r"\bpart\s+def")
        return "\n\n".join(found) if found else sysml_code
    return sysml_code


def _safe(text: str, wrap_width: int = 0) -> str:
    cleaned = re.sub(r'[\r\n"\[\]{}<>]+', " ", str(text or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return "System"
    if wrap_width > 0 and len(cleaned) > wrap_width:
        words, lines, cur = cleaned.split(" "), [], ""
        for w in words:
            if cur and len(cur) + 1 + len(w) > wrap_width:
                lines.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            lines.append(cur)
        return "\\n".join(lines)
    return cleaned


def _alias(name: str, fallback: str = "node") -> str:
    slug = re.sub(r"[^A-Za-z0-9_]", "_", str(name or ""))
    if not slug or slug[0].isdigit():
        slug = f"{fallback}_{slug}"
    return slug


def _sum_if_complete(parts: list[dict[str, Any]], attribute: str) -> float | None:
    values = [part[attribute] for part in parts]
    if not values or any(value is None for value in values):
        return None
    return sum(float(value) for value in values)


def _encode_plantuml(source: str) -> str:
    compressed = zlib.compress(source.encode("utf-8"), 9)[2:-4]
    out: list[str] = []
    for i in range(0, len(compressed), 3):
        b1 = compressed[i]
        b2 = compressed[i + 1] if i + 1 < len(compressed) else 0
        b3 = compressed[i + 2] if i + 2 < len(compressed) else 0
        out.append(_PLANTUML_ALPHABET[b1 >> 2])
        out.append(_PLANTUML_ALPHABET[((b1 & 0x3) << 4) | (b2 >> 4)])
        out.append(_PLANTUML_ALPHABET[((b2 & 0xF) << 2) | (b3 >> 6)])
        out.append(_PLANTUML_ALPHABET[b3 & 0x3F])
    return "".join(out)


def _values_text(pdef_name: str, parsed: ParsedSysML) -> str:
    leaf = next((p for p in parsed.parts if p["name"] == pdef_name), None)
    if leaf is None:
        return ""
    mass = f"{leaf['mass_kg']} kg" if leaf["mass_kg"] is not None else "masse non spécifiée"
    power = f"{leaf['power_w']} W" if leaf["power_w"] is not None else "puissance non spécifiée"
    return f"{mass} | {power}"


def _bdd(parsed: ParsedSysML, proj: str) -> list[str]:
    model = parsed.model
    lines = ["@startuml", f"title Block Definition Diagram (hiérarchie) - {proj}", _THEME_HEADER, "top to bottom direction", "hide empty members", "hide circle"]
    if not model.part_defs:
        lines += ['note "Aucun part def dans le code SysML v2." as empty_bdd', "@enduml"]
        return lines
    for name, pdef in model.part_defs.items():
        if name == "PowerBudget":
            continue
        stereo = "<<system>>" if pdef.parts else "<<block>>"
        lines.append(f'class "{_safe(name)}" as {_alias(name, "B")} {stereo} {{')
        for port in pdef.ports.values():
            lines.append(f"  {port.direction or 'port'} {port.name} : {port.type}")
        values = _values_text(name, parsed)
        if values:
            lines.append(f"  {values}")
        lines.append("}")
    for name, pdef in model.part_defs.items():
        for usage, type_name in pdef.parts.items():
            if type_name in model.part_defs:
                lines.append(f'{_alias(name, "B")} *-- "1" {_alias(type_name, "B")} : {usage}')
    if model.root() is None and len(model.part_defs) > 1:
        lines.append('note "Aucun bloc système ne compose ces blocs : hiérarchie absente du modèle." as no_root')
    lines.append("@enduml")
    return lines


def _req_diagram(parsed: ParsedSysML, proj: str) -> list[str]:
    model = parsed.model
    lines = ["@startuml", f"title Requirement Diagram - {proj}", _THEME_HEADER, "left to right direction"]
    if not model.requirements:
        lines += ['note "Aucune requirement def dans le code SysML v2." as empty_req', "@enduml"]
        return lines
    for rid, doc in model.requirements.items():
        lines.append(f'rectangle "{_safe(rid)}\\n{_safe(doc or rid, 38)}" as {_alias(rid, "R")} <<requirement>> #EFF6FF')
    targets = {t.split(".")[0] for _r, t in model.satisfies if t}
    for t in targets:
        lines.append(f'rectangle "{_safe(t)}" as {_alias("T_" + t)} <<block>> #DBEAFE')
    for rid, target in model.satisfies:
        if target and rid in model.requirements:
            lines.append(f'{_alias("T_" + target.split(".")[0])} ..> {_alias(rid, "R")} : <<satisfy>>')
    unsatisfied = [rid for rid in model.requirements if rid not in {r for r, _ in model.satisfies}]
    for rid in unsatisfied:
        lines.append(f"note right of {_alias(rid, 'R')} : non satisfaite")
    lines.append("@enduml")
    return lines


def _ibd(parsed: ParsedSysML, proj: str) -> list[str]:
    model = parsed.model
    total_mass = _sum_if_complete(parsed.parts, "mass_kg")
    total_power = _sum_if_complete(parsed.parts, "power_w")
    mass_text = f"{total_mass:.1f} kg" if total_mass is not None else "non spécifiée"
    power_text = f"{total_power:.0f} W" if total_power is not None else "non spécifiée"
    lines = [
        "@startuml",
        f"title Internal Block Diagram - {proj}\\nMasse : {mass_text} | Puissance : {power_text}",
        _THEME_HEADER,
        "left to right direction",
    ]
    root = model.root()
    if root is None:
        lines.append(f'package "{proj}" {{')
        for idx, p in enumerate(parsed.parts):
            ports = ", ".join(f"{pt['direction']} {pt['name']}:{pt['type']}" for pt in p["ports"])
            body = f"{_safe(p['name'])}\\n{_values_text(p['name'], parsed)}"
            if ports:
                body += f"\\n[{ports}]"
            lines.append(f'  rectangle "{body}" as {_alias(p["name"], f"B{idx}")} <<part def>>')
        lines.append("}")
        lines.append('note "Aucun bloc système avec des parts et des connect : assemblage absent du modèle." as no_root')
        lines.append("@enduml")
        return lines

    lines.append(f'rectangle "{_safe(root.name)}" as ctx {{')
    for usage, type_name in root.parts.items():
        pdef = model.part_defs.get(type_name)
        label = f"{usage} : {type_name}"
        values = _values_text(type_name, parsed)
        if values:
            label += f"\\n{values}"
        lines.append(f'  component "{_safe(label)}" as {_alias(usage, "U")} {{')
        for port in (pdef.ports.values() if pdef else []):
            kw = {"in": "portin", "out": "portout"}.get(port.direction, "port")
            lines.append(f'    {kw} "{port.name}" as {_alias(usage + "__" + port.name, "P")}')
        lines.append("  }")
    lines.append("}")
    for si, sp, di, dp in root.connections:
        src_type = model.part_defs.get(root.parts.get(si, ""))
        ptype = src_type.ports[sp].type if src_type and sp in src_type.ports else ""
        lines.append(f'{_alias(si + "__" + sp, "P")} --> {_alias(di + "__" + dp, "P")} : {ptype}')
    lines.append("@enduml")
    return lines


def _stm(parsed: ParsedSysML, proj: str, spec: DiagramSpec | None) -> list[str]:
    lines = ["@startuml", f"title State Machine - {proj}", _THEME_HEADER]
    machines = [sm for sm in parsed.model.state_machines if sm.states]
    if not machines:
        lines += ['note "Aucun state def dans le code SysML v2." as empty_stm', "@enduml"]
        return lines
    if spec is not None and spec.layout_direction == "DOWN":
        lines.append("top to bottom direction")
    for sm in machines:
        lines.append(f'state "{_safe(sm.name)}" as {_alias(sm.name, "M")} {{')
        for st in sm.states:
            lines.append(f'  state "{_safe(st)}" as {_alias(sm.name + "__" + st, "S")}')
        if sm.initial:
            lines.append(f"  [*] --> {_alias(sm.name + '__' + sm.initial, 'S')}")
        for src, trig, dst in sm.transitions:
            label = f" : {_safe(trig)}" if trig else ""
            lines.append(f"  {_alias(sm.name + '__' + src, 'S')} --> {_alias(sm.name + '__' + dst, 'S')}{label}")
        if not sm.transitions:
            lines.append(f"  note \"Aucune transition dans {_safe(sm.name)}\" as N_{_alias(sm.name, 'M')}")
        lines.append("}")
    lines.append("@enduml")
    return lines


def _act(parsed: ParsedSysML, proj: str) -> list[str]:
    flows = [af for af in parsed.model.action_flows if af.actions]
    if not flows:
        return [
            "@startuml",
            f"title Activity - {proj}",
            _THEME_HEADER,
            'note "Aucun action def dans le code SysML v2 : la vue d\'activité ne peut pas être dessinée." as empty_act',
            "@enduml",
        ]
    lines = ["@startuml", f"title Activity - {proj}", _THEME_HEADER]
    for af in flows:
        lines.append(f"partition {_safe(af.name)} {{")
        order = list(af.actions)
        if af.successions:
            nexts = {a: b for a, b in af.successions}
            starts = [a for a in af.actions if a not in nexts.values()] or [af.actions[0]]
            order, cur, seen = [], starts[0], set()
            while cur and cur not in seen:
                order.append(cur)
                seen.add(cur)
                cur = nexts.get(cur)
            order += [a for a in af.actions if a not in seen]
        lines.append("start")
        for action in order:
            lines.append(f":{_safe(action)};")
        lines.append("stop")
        lines.append("}")
    lines.append("@enduml")
    return lines


def _par(parsed: ParsedSysML, proj: str) -> list[str]:
    total_mass = _sum_if_complete(parsed.parts, "mass_kg")
    total_power = _sum_if_complete(parsed.parts, "power_w")
    lines = [
        "@startuml",
        f"title Constraint & Budget View - {proj}",
        _THEME_HEADER,
        'package "Budgets extraits du code SysML v2" {',
        '  object "PowerBudget & Bilan" as total {',
        f"    Somme mass_kg = {total_mass:.2f} kg" if total_mass is not None else "    Somme mass_kg = non spécifiée",
        f"    Somme power_w = {total_power:.1f} W" if total_power is not None else "    Somme power_w = non spécifiée",
    ]
    for k, v in parsed.power_budget.items():
        lines.append(f"    {k} = {v}")
    lines.extend(["  }", "}"])
    for idx, p in enumerate(parsed.parts):
        al = _alias(p["name"], f"P{idx}")
        mass_text = f"{p['mass_kg']} kg" if p["mass_kg"] is not None else "non spécifiée"
        power_text = f"{p['power_w']} W" if p["power_w"] is not None else "non spécifiée"
        lines.extend([
            f'object "{_safe(p["name"])}" as {al} {{',
            f"  mass_kg = {mass_text}",
            f"  power_w = {power_text}",
            "}",
            f"{al} ..> total : contribue",
        ])
    lines.append("@enduml")
    return lines


def build_plantuml_source(
    result: Livrable2Result,
    diagram_type: str,
    raw_prompt: str = "",
    spec: DiagramSpec | None = None,
) -> str:
    """Generate PlantUML source strictly from parsed `result.sysml_code`."""
    parsed = parse_sysml_code(result.sysml_code)
    proj = _safe(parsed.project_name)
    if diagram_type == "context_bdd":
        lines = _bdd(parsed, proj)
    elif diagram_type in ("req", "uc"):
        lines = _req_diagram(parsed, proj)
    elif diagram_type == "stm":
        lines = _stm(parsed, proj, spec)
    elif diagram_type == "act":
        lines = _act(parsed, proj)
    elif diagram_type == "par":
        lines = _par(parsed, proj)
    else:
        lines = _ibd(parsed, proj)
    return "\n".join(lines)


def render_plantuml_to_png(puml_source: str, output_path: str, timeout_s: float = 15.0) -> tuple[bool, str]:
    """Render PlantUML to PNG via Kroki, then plantuml.com. Returns (ok, error message)."""
    headers = {"Content-Type": "text/plain; charset=utf-8", "User-Agent": "SysmEasy/3.0"}
    errors: list[str] = []
    try:
        req = urllib.request.Request(_KROKI_URL, data=puml_source.encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            png_bytes = resp.read()
        if png_bytes.startswith(b"\x89PNG"):
            with open(output_path, "wb") as f:
                f.write(png_bytes)
            return True, ""
        errors.append("Kroki : réponse non PNG")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        errors.append(f"Kroki : {exc}")
    try:
        req = urllib.request.Request(f"{_PLANTUML_URL}/{_encode_plantuml(puml_source)}", headers={"User-Agent": "SysmEasy/3.0"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            png_bytes = resp.read()
        if png_bytes.startswith(b"\x89PNG"):
            with open(output_path, "wb") as f:
                f.write(png_bytes)
            return True, ""
        errors.append("PlantUML : réponse non PNG")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        errors.append(f"PlantUML : {exc}")
    message = "Rendu du diagramme impossible (" + " ; ".join(errors) + ")."
    logger.warning(message)
    return False, message


def render_selected_diagrams(
    result: Livrable2Result,
    plan: DiagramPlan,
    output_dir: str,
    raw_prompt: str = "",
) -> list[dict[str, Any]]:
    """Render all diagrams chosen by DiagramPlan strictly from `result.sysml_code`."""
    os.makedirs(output_dir, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", result.project_name.lower()).strip("_") or "custom"
    rendered: list[dict[str, Any]] = []
    for spec in plan.diagrams:
        fname = f"dyn_{slug}_{spec.type}.png"
        fpath = os.path.join(output_dir, fname)
        if os.path.isfile(fpath):
            os.remove(fpath)
        puml_source = build_plantuml_source(result, spec.type, raw_prompt=raw_prompt, spec=spec)
        ok, error = render_plantuml_to_png(puml_source, fpath)
        rendered.append({
            "type": spec.type,
            "title": spec.title,
            "comment": spec.comment,
            "img_url": f"/images/{fname}" if ok else "",
            "img_path": fpath if ok else "",
            "render_error": error,
            "plantuml_source": puml_source,
            "sysml_code": extract_sysml_slice(result.sysml_code, spec.type),
        })
    return rendered

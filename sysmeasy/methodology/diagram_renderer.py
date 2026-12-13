"""PlantUML diagram renderer derived strictly from parsed SysML v2 code (single source of truth).

Every view is built from `sysml_code` only (via `sysmeasy.verification.sysml_tree`), so a
diagram never shows an element that is absent from the model. Views:

- `general`     : SysML v2 general view (OMG pilot style): definitions, usages, nesting with
                  multiplicities, typing, specialization, references, connections and flows.
- `context_bdd` : definitions only: composition (with multiplicities), specialization,
                  references, attributes and ports.
- `req` / `uc`  : every `requirement def` with its text and `satisfy` links.
- `ibd`         : interconnection view of the system assembly: nested parts, ports,
                  connections, interfaces and item flows.
- `stm`         : states, initial state, entry/do/exit behaviours and transitions with
                  trigger, `via` port, guard and effect.
- `act`         : action flow: parameters, actions, decisions/merges, loops, successions
                  with guards and item flows.
- `seq`         : messages exchanged between the parts of an occurrence.
- `par`         : budgets read from `mass_kg` / `power_w` attributes (unknown stays unknown).

Mass and power are only shown when the model itself declares them. Rendering uses Kroki,
then the public PlantUML server. If both fail, no image is written and the failure is
reported to the caller (no placeholder image).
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
from sysmeasy.verification.sysml_model import SysMLModel, normalize_req_id, parse_model
from sysmeasy.verification.sysml_tree import (
    ActionGraph,
    Element,
    action_graphs,
    sequence_graphs,
    short_name,
    state_graphs,
    walk,
)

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
skinparam class {
  BackgroundColor #FFFFFF
  BorderColor #1E3A8A
  FontColor #0F172A
  StereotypeFontColor #334155
}
skinparam note {
  BackgroundColor #FFFBEB
  BorderColor #F59E0B
  FontColor #78350F
}"""

_STRUCTURE_KINDS = {"part", "item", "attribute", "port", "connection", "interface", "enum", "occurrence", "allocation"}
_BEHAVIOUR_KINDS = {"action", "state", "calc", "constraint", "requirement", "use case", "analysis case",
                    "verification case", "concern", "view", "viewpoint"}
_TRACE_REQ = re.compile(r"(?i)^req[-_ ]?\d+$")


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

    @property
    def has_budget(self) -> bool:
        """True when the model itself declares a mass or a power value."""
        return any(p["mass_kg"] is not None or p["power_w"] is not None for p in self.parts)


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
            continue
        parsed.parts.append({
            "name": pdef.name,
            "mass_kg": _number(pdef.attributes.get("mass_kg")),
            "power_w": _number(pdef.attributes.get("power_w")),
            "ports": [{"direction": p.direction, "name": p.name, "type": p.type} for p in pdef.ports.values()],
        })
    for assembly in model.assemblies():
        parsed.connections.extend((link.si, link.sp, link.di, link.dp) for link in assembly.connections)
    for sm in model.state_machines:
        parsed.states.extend(sm.states)
        parsed.transitions.extend(sm.transitions)
    parsed.satisfies = list(model.satisfies)
    return parsed


def _blocks(sysml_code: str, header: str) -> list[str]:
    out = []
    for m in re.finditer(r"(?m)^[ \t]*(?:\w+[ \t]+)*?" + header + r"\b[^;{]*\{", sysml_code):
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


def extract_sysml_slice(sysml_code: str, diagram_type: str) -> str:
    """Return the SysML v2 text relevant to a view (shown under the diagram in the PDF)."""
    if not sysml_code.strip():
        return ""
    satisfy_lines = re.findall(r"^\s*(satisfy\s+[^;]+;)", sysml_code, re.MULTILINE)
    if diagram_type == "stm":
        found = _blocks(sysml_code, r"state")
        return "\n\n".join(_outermost(found)) if found else "// Aucun bloc state dans ce modèle."
    if diagram_type == "act":
        found = _blocks(sysml_code, r"action")
        return "\n\n".join(_outermost(found)) if found else "// Aucun bloc action dans ce modèle."
    if diagram_type == "seq":
        found = _blocks(sysml_code, r"occurrence")
        return "\n\n".join(_outermost(found)) if found else sysml_code
    if diagram_type in ("req", "uc"):
        found = _blocks(sysml_code, r"requirement\s+def") + [s.strip() for s in satisfy_lines]
        return "\n\n".join(found) if found else "// Aucune requirement def dans ce modèle."
    if diagram_type == "par":
        found = _blocks(sysml_code, r"part\s+def\s+(?=PowerBudget)")
        return "\n\n".join(found) if found else sysml_code
    if diagram_type in ("context_bdd", "ibd"):
        pdefs = re.findall(r"^\s*(port\s+def\s+\w+\s*;)", sysml_code, re.MULTILINE)
        found = pdefs + _outermost(_blocks(sysml_code, r"(?:part|port|connection|interface)"))
        return "\n\n".join(found) if found else sysml_code
    return sysml_code


def _outermost(blocks: list[str]) -> list[str]:
    return [b for b in blocks if not any(b != other and b in other for other in blocks)]


# ---------------------------------------------------------------------------- helpers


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


def _label(text: str, limit: int = 90) -> str:
    """Text kept as written (multiplicities, operators) but safe inside a PlantUML label."""
    cleaned = " ".join(str(text or "").replace('"', "'").replace("{", "(").replace("}", ")").split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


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
    if not parsed.has_budget:
        return ""
    leaf = next((p for p in parsed.parts if p["name"] == pdef_name), None)
    if leaf is None:
        return ""
    mass = f"{leaf['mass_kg']} kg" if leaf["mass_kg"] is not None else "masse non spécifiée"
    power = f"{leaf['power_w']} W" if leaf["power_w"] is not None else "puissance non spécifiée"
    return f"{mass} | {power}"


def _is_trace_requirement(el: Element) -> bool:
    return el.kind == "requirement" and bool(_TRACE_REQ.match(el.name or ""))


_CONTROL = {"merge", "decide", "fork", "join", "assign", "loop", "accept", "send", "event", "block"}
_NODE_FEATURES = {"part", "port", "item", "occurrence"}


def _is_node_feature(owner: Element, c: Element) -> bool:
    """Features drawn as their own usage node (OMG general view) rather than as a compartment line."""
    return (owner.kind in _STRUCTURE_KINDS and c.kind in _NODE_FEATURES and bool(c.name)
            and not c.is_def and not c.is_end)


def _section(owner: Element, c: Element) -> str:
    if c.kind == "port":
        return "ports"
    if c.direction and owner.kind not in _STRUCTURE_KINDS:
        return "parameters"
    if c.role in ("entry", "do", "exit"):
        return "behaviours"
    if c.role in ("require", "assume", "assert") or c.kind == "constraint":
        return "constraints"
    if c.is_end:
        return "ends"
    return {"attribute": "attributes", "feature": "attributes", "port": "ports", "part": "parts",
            "item": "items", "action": "actions", "state": "states", "subject": "subject",
            "return": "result", "calc": "calculations", "occurrence": "occurrences"}.get(c.kind, c.kind)


def _feature_text(c: Element) -> str:
    if c.role in ("require", "assume", "assert"):
        return f"{c.role} " + _label("; ".join(c.expressions) or c.signature(), 60)
    if c.role in ("entry", "do", "exit"):
        return f"{c.role} {c.name or c.type}"
    prefix = " ".join(x for x in (c.direction, "ref" if c.is_ref else "") if x)
    text = f"{prefix} {c.signature() or c.kind}".strip()
    if c.value:
        text += f" = {c.value}"
    return _label(text)


def _feature_lines(el: Element, *, omit: set[str] | None = None, nodes: bool = False) -> list[str]:
    """Titled compartments of a definition or usage, as written in the model."""
    sections: dict[str, list[str]] = {}
    for c in el.children:
        if c.kind in _CONTROL or c.is_def or (omit and c.kind in omit and not c.direction):
            continue
        if nodes and _is_node_feature(el, c):
            continue
        if c.kind in ("connection", "interface", "flow", "allocation") and not c.children:
            continue
        sections.setdefault(_section(el, c), []).append(_feature_text(c))
    if el.expressions:
        sections.setdefault("constraints" if el.kind != "calc" else "expressions", []).extend(
            _label(e, 80) for e in el.expressions)
    for r in el.relations:
        if r.kind == "connect":
            typed = f"{r.name or ''}: {r.label} " if r.label else ""
            sections.setdefault("connections", []).append(_label(f"{typed}connect {r.src} to {r.dst}"))
        elif r.kind == "flow":
            sections.setdefault("flows", []).append(
                _label(f"flow {('of ' + r.label + ' ') if r.label else ''}{r.src} to {r.dst}"))
    lines = [_label(el.doc, 70)] if el.doc else []
    for title, items in sections.items():
        lines.append(f".. {title} ..")
        lines.extend(items)
    return lines


def _mult(c: Element) -> str:
    return f' "{_label(c.multiplicity.strip("[]"))}"' if c.multiplicity else ""


def _class(lines: list[str], alias: str, title: str, stereotype: str, members: list[str], indent: str = "") -> None:
    lines.append(f'{indent}class "{_label(title)}" as {alias} <<{stereotype}>> {{')
    for m in members:
        lines.append(f"{indent}  {m}")
    lines.append(f"{indent}}}")


# ------------------------------------------------------------------------ general view


class _Aliases:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.used: dict[str, str] = {}

    def get(self, key: str) -> str:
        if key not in self.used:
            base = _alias(key, self.prefix)
            alias, n = f"{self.prefix}_{base}", 1
            while alias in self.used.values():
                n += 1
                alias = f"{self.prefix}_{base}_{n}"
            self.used[key] = alias
        return self.used[key]


def _general(parsed: ParsedSysML, proj: str) -> list[str]:
    tree = parsed.model.tree
    lines = ["@startuml", f"title Vue générale SysML v2 - {proj}", _THEME_HEADER,
             "hide empty members", "hide circle", "skinparam linetype polyline"]
    defs = _Aliases("D")
    uses = _Aliases("U")
    edges: list[str] = []
    def_names = {el.name for el, _ in walk(tree) if el.is_def and el.name and not _is_trace_requirement(el)}

    def type_alias(type_name: str) -> str | None:
        name = short_name(type_name)
        return defs.get(name) if name in def_names else None

    def emit_features(owner: Element, alias: str, path: str, indent: str) -> None:
        for c in owner.children:
            if _is_node_feature(owner, c):
                child = emit_usage(c, f"{path}.{c.name}", indent)
                arrow = "*--" if c.kind == "part" and not c.is_ref else "o--"
                edges.append(f"{alias} {arrow}{_mult(c)} {child}")
            elif c.is_end and c.type:
                target = type_alias(c.type)
                if target:
                    edges.append(f"{alias} o--{_mult(c)} {target} : {_label(c.name)}")
        for r in owner.relations:
            if r.kind not in ("connect", "flow"):
                continue
            src = _usage_target(uses, path, r.src)
            dst = _usage_target(uses, path, r.dst)
            if not src or not dst:
                continue
            if r.kind == "connect":
                text = f"«{r.connector}» {short_name(r.label)}" if r.label else ""
                edges.append(f"{src} -[thickness=3]- {dst}" + (f" : {_label(text)}" if text else ""))
            else:
                edges.append(f"{src} -[dashed]-> {dst} : {_label('flow ' + (r.label or r.src.split('.')[-1]))}")

    def emit_definition(el: Element, indent: str) -> None:
        alias = defs.get(el.name)
        title = ("abstract " if el.is_abstract else "") + el.name
        _class(lines, alias, title, el.keyword(), _feature_lines(el, nodes=True), indent)
        for sup in el.specializes:
            target = type_alias(sup)
            if target:
                edges.append(f"{alias} --|> {target}")
        emit_features(el, alias, el.name, indent)

    def emit_usage(el: Element, path: str, indent: str) -> str:
        alias = uses.get(path)
        title = f"{el.direction} {el.signature() or el.kind}".strip()
        _class(lines, alias, title, el.keyword(), _feature_lines(el, nodes=True), indent)
        target = type_alias(el.type) if el.type else None
        if target:
            edges.append(f"{alias} ..|> {target}")
        emit_features(el, alias, path, indent)
        return alias

    def emit_container(container: Element, indent: str) -> None:
        for el in container.children:
            if el.kind == "package":
                lines.append(f'{indent}package "{_label(el.name)}" {{')
                emit_container(el, indent + "  ")
                lines.append(f"{indent}}}")
            elif el.is_def and el.name and not _is_trace_requirement(el):
                emit_definition(el, indent)
            elif (not el.is_def and el.name and el.kind in (_STRUCTURE_KINDS | _BEHAVIOUR_KINDS)
                  and not el.direction and not _is_trace_requirement(el)):
                emit_usage(el, el.name, indent)

    top = [el for el in tree.children if el.kind == "package"]
    if len(top) == 1:
        emit_container(top[0], "")
    else:
        emit_container(tree, "")
    if not defs.used and not uses.used:
        lines.append('note "Aucune définition ni usage dans le code SysML v2." as empty_general')
    lines.extend(dict.fromkeys(edges))
    lines.append("@enduml")
    return lines


def _usage_target(uses: _Aliases, owner_path: str, ref: str) -> str | None:
    """Alias of the deepest declared usage named by `ref` inside `owner_path`."""
    segments = ref.split(".")
    best = None
    for k in range(1, len(segments) + 1):
        key = ".".join([owner_path, *segments[:k]])
        if key in uses.used:
            best = uses.used[key]
    return best


# --------------------------------------------------------------------------- BDD view


def _bdd(parsed: ParsedSysML, proj: str) -> list[str]:
    model = parsed.model
    tree = model.tree
    lines = ["@startuml", f"title Block Definition Diagram (hiérarchie) - {proj}", _THEME_HEADER,
             "top to bottom direction", "hide empty members", "hide circle"]
    structural = [el for el, _ in walk(tree) if el.is_def and el.name and el.kind in _STRUCTURE_KINDS]
    if not structural:
        lines += ['note "Aucune définition structurelle (part def, item def…) dans le code SysML v2." as empty_bdd', "@enduml"]
        return lines
    names = {el.name for el in structural}
    aliases = _Aliases("B")
    edges: list[str] = []
    for el in structural:
        if el.name == "PowerBudget":
            continue
        members = _feature_lines(el, omit={"part"})
        values = _values_text(el.name, parsed)
        if values:
            members.append(values)
        stereo = "system" if el.kind == "part" and model.root() is not None and model.root().name == el.name else el.keyword()
        _class(lines, aliases.get(el.name), ("abstract " if el.is_abstract else "") + el.name, stereo, members)
        for sup in el.specializes:
            if short_name(sup) in names:
                edges.append(f"{aliases.get(el.name)} --|> {aliases.get(short_name(sup))}")
        for c in el.children:
            target = short_name(c.type) if c.type else ""
            if target not in names or not c.name:
                continue
            if c.kind == "part" and not c.is_def:
                arrow = "o--" if c.is_ref else "*--"
                edges.append(f"{aliases.get(el.name)} {arrow}{_mult(c)} {aliases.get(target)} : {_label(c.name)}")
            elif c.is_end:
                edges.append(f"{aliases.get(el.name)} o--{_mult(c)} {aliases.get(target)} : {_label(c.name)}")

    def usage_edges(el: Element, owner_type: str) -> None:
        for c in el.children:
            if c.kind != "part" or c.is_def or not c.name:
                continue
            child_type = short_name(c.type) if c.type else ""
            if owner_type in names and child_type in names:
                arrow = "o--" if c.is_ref else "*--"
                edges.append(f"{aliases.get(owner_type)} {arrow}{_mult(c)} {aliases.get(child_type)} : {_label(c.name)}")
            usage_edges(c, child_type)

    for el, _ in walk(tree):
        if el.kind == "part" and not el.is_def and el.children and el.type:
            usage_edges(el, short_name(el.type))
    if model.root() is None and len(model.part_defs) > 1 and not edges:
        lines.append('note "Aucun bloc système ne compose ces blocs : hiérarchie absente du modèle." as no_root')
    lines.extend(dict.fromkeys(edges))
    lines.append("@enduml")
    return lines


# --------------------------------------------------------------------------- req view


def _req_diagram(parsed: ParsedSysML, proj: str) -> list[str]:
    model = parsed.model
    lines = ["@startuml", f"title Requirement Diagram - {proj}", _THEME_HEADER, "left to right direction"]
    reqs = [el for el, _ in walk(model.tree) if el.kind == "requirement" and el.is_def and el.name]
    if not reqs:
        lines += ['note "Aucune requirement def dans le code SysML v2." as empty_req', "@enduml"]
        return lines
    for el in reqs:
        rid = normalize_req_id(el.name)
        extra = [f"subject {c.signature()}" for c in el.children if c.kind == "subject"]
        extra += [f"{c.role} " + "; ".join(c.expressions) for c in el.children if c.role in ("require", "assume") and c.expressions]
        body = "\\n".join([_safe(rid), _safe(el.doc or rid, 38), *(_safe(x, 38) for x in extra)])
        lines.append(f'rectangle "{body}" as {_alias(rid, "R")} <<requirement>> #EFF6FF')
        for sup in el.specializes:
            sup_id = normalize_req_id(short_name(sup))
            if sup_id in model.requirements:
                lines.append(f"{_alias(rid, 'R')} --|> {_alias(sup_id, 'R')}")
    targets = {t.split(".")[0] for _r, t in model.satisfies if t}
    for t in targets:
        lines.append(f'rectangle "{_safe(t)}" as {_alias("T_" + t)} <<block>> #DBEAFE')
    for rid, target in model.satisfies:
        if target and rid in model.requirements:
            lines.append(f'{_alias("T_" + target.split(".")[0])} ..> {_alias(rid, "R")} : <<satisfy>>')
    trace_ids = [rid for rid in model.requirements if _TRACE_REQ.match(rid)]
    for rid in trace_ids:
        if rid not in {r for r, _ in model.satisfies}:
            lines.append(f"note right of {_alias(rid, 'R')} : non satisfaite")
    lines.append("@enduml")
    return lines


# --------------------------------------------------------------------------- IBD view


def _ibd(parsed: ParsedSysML, proj: str) -> list[str]:
    model = parsed.model
    title = f"Internal Block Diagram - {proj}"
    if parsed.has_budget:
        total_mass = _sum_if_complete(parsed.parts, "mass_kg")
        total_power = _sum_if_complete(parsed.parts, "power_w")
        mass_text = f"{total_mass:.1f} kg" if total_mass is not None else "non spécifiée"
        power_text = f"{total_power:.0f} W" if total_power is not None else "non spécifiée"
        title += f"\\nMasse : {mass_text} | Puissance : {power_text}"
    lines = ["@startuml", f"title {title}", _THEME_HEADER, "left to right direction"]
    root = model.root()
    if root is None:
        lines.append(f'package "{proj}" {{')
        for idx, p in enumerate(parsed.parts):
            ports = ", ".join(f"{pt['direction']} {pt['name']}:{pt['type']}" for pt in p["ports"])
            body = _safe(p["name"])
            values = _values_text(p["name"], parsed)
            if values:
                body += f"\\n{values}"
            if ports:
                body += f"\\n[{ports}]"
            lines.append(f'  rectangle "{body}" as {_alias(p["name"], f"B{idx}")} <<part def>>')
        lines.append("}")
        lines.append('note "Aucun bloc système avec des parts et des connect : assemblage absent du modèle." as no_root')
        lines.append("@enduml")
        return lines

    aliases = _Aliases("U")
    port_alias: dict[str, str] = {}

    def emit_part(assembly: Any, usage: str, path: str, indent: str, depth: int) -> None:
        type_name = assembly.parts.get(usage) or assembly.refs.get(usage, "")
        target = model.type_of(assembly, usage)
        mult = assembly.multiplicities.get(usage, "")
        label = f"{usage} : {type_name}{mult}" if type_name else f"{usage}{mult}"
        values = _values_text(type_name, parsed)
        if values:
            label += f"\\n{values}"
        lines.append(f'{indent}component "{_label(label)}" as {aliases.get(path)} {{')
        ports = {}
        if target is not None:
            base = model.part_defs.get(target.type_name)
            ports = {**(base.ports if base else {}), **target.ports}
        for port in ports.values():
            kw = {"in": "portin", "out": "portout"}.get(port.direction, "port")
            alias = aliases.get(f"{path}.{port.name}")
            port_alias[f"{path}.{port.name}"] = alias
            conj = "~" if port.conjugated else ""
            lines.append(f'{indent}  {kw} "{_label(port.name + " : " + conj + port.type)}" as {alias}')
        if target is not None and depth < 2:
            for sub in (*target.parts, *target.refs):
                emit_part(target, sub, f"{path}.{sub}", indent + "  ", depth + 1)
        lines.append(f"{indent}}}")

    root_label = f"{root.name} : {root.type_name}" if root.is_usage and root.type_name else root.name
    lines.append(f'component "{_label(root_label)}" as ctx {{')
    for port in root.ports.values():
        kw = {"in": "portin", "out": "portout"}.get(port.direction, "port")
        alias = aliases.get(f"@{port.name}")
        port_alias[port.name] = alias
        lines.append(f'  {kw} "{_label(port.name + " : " + port.type)}" as {alias}')
    for usage in (*root.parts, *root.refs):
        emit_part(root, usage, usage, "  ", 1)
    lines.append("}")

    def resolve(path: str) -> str | None:
        segments = path.split(".")
        best = None
        for k in range(1, len(segments) + 1):
            key = ".".join(segments[:k])
            best = port_alias.get(key) or aliases.used.get(key) or best
        return best

    def emit_links(assembly: Any, prefix: str) -> None:
        for link in assembly.connections:
            src = resolve(prefix + link.src)
            dst = resolve(prefix + link.dst)
            if not src or not dst:
                continue
            if link.kind == "flow":
                lines.append(f"{src} ..> {dst} : {_label('flow ' + (link.type or link.src.split('.')[-1]))}")
            elif link.kind in ("interface", "connection") and link.type:
                lines.append(f"{src} == {dst} : {_label('«' + link.kind + '» ' + link.type)}")
            else:
                src_port = _port_type(model, assembly, link.src)
                arrow = "-->" if src_port is not None and src_port.direction == "out" else "--"
                lines.append(f"{src} {arrow} {dst}" + (f" : {_label(src_port.type)}" if src_port is not None else ""))
        for usage, nested in assembly.nested.items():
            emit_links(nested, f"{prefix}{usage}.")

    emit_links(root, "")
    lines.append("@enduml")
    return lines


def _port_type(model: SysMLModel, assembly: Any, path: str) -> Any:
    segments = path.split(".")
    if len(segments) < 2:
        return assembly.ports.get(segments[0])
    target = model.type_of(assembly, segments[0])
    if target is None:
        return None
    base = model.part_defs.get(target.type_name)
    ports = {**(base.ports if base else {}), **target.ports}
    return ports.get(segments[1])


# --------------------------------------------------------------------------- STM view


def _transition_label(t: Any) -> str:
    text = t.label or ""
    if t.via:
        text += f" via {t.via}"
    if t.guard:
        text += f" [{t.guard}]"
    if t.effect:
        text += f" / {t.effect}"
    return _label(text.strip())


def _stm(parsed: ParsedSysML, proj: str, spec: DiagramSpec | None) -> list[str]:
    lines = ["@startuml", f"title State Machine - {proj}", _THEME_HEADER, "hide empty description"]
    graphs = [g for g in state_graphs(parsed.model.tree) if g.states]
    if not graphs:
        lines += ['note "Aucune machine à états dans le code SysML v2." as empty_stm', "@enduml"]
        return lines
    if spec is not None and spec.layout_direction == "DOWN":
        lines.append("top to bottom direction")
    for gi, g in enumerate(graphs):
        machine = _alias(f"M{gi}_{g.name}", "M")
        title = g.name + (f" : {g.owner.type}" if g.owner.type and not g.owner.is_def else "")
        lines.append(f'state "{_label(title)}" as {machine} {{')
        for p in g.params:
            lines.append(f"  {machine} : {_label(p)}")

        def sid(name: str, _m: str = machine) -> str:
            return "[*]" if name == "done" else _alias(f"{_m}__{name}", "S")

        for st in g.states:
            lines.append(f'  state "{_label(st)}" as {sid(st)}')
            for b in g.behaviours.get(st, []):
                lines.append(f"  {sid(st)} : {_label(b)}")
        if g.initial:
            lines.append(f"  [*] --> {sid(g.initial)}")
        for t in g.transitions:
            label = _transition_label(t)
            lines.append(f"  {sid(t.src)} --> {sid(t.dst)}" + (f" : {label}" if label else ""))
        if not g.transitions:
            lines.append(f"  note \"Aucune transition dans {_safe(g.name)}\" as N_{machine}")
        lines.append("}")
    lines.append("@enduml")
    return lines


# --------------------------------------------------------------------------- ACT view


def _act_graph(lines: list[str], graph: ActionGraph, prefix: str, indent: str) -> None:
    def nid(name: str) -> str:
        node = graph.nodes.get(name)
        if node is not None and node.kind in ("start", "done"):
            return "[*]"
        return _alias(f"{prefix}__{name}", "A")

    for node in graph.nodes.values():
        alias = nid(node.name)
        if node.kind in ("start", "done"):
            continue
        if node.kind in ("decide", "merge"):
            lines.append(f"{indent}state {alias} <<choice>>")
            continue
        if node.kind in ("fork", "join"):
            lines.append(f"{indent}state {alias} <<{node.kind}>>")
            continue
        if node.kind == "param":
            pseudo = "entryPoint" if node.label.startswith("in ") else "exitPoint"
            lines.append(f'{indent}state "{_label(node.label)}" as {alias} <<{pseudo}>>')
            continue
        if node.kind == "loop" and node.graph is not None:
            lines.append(f'{indent}state "{_label(node.label)}" as {alias} {{')
            _act_graph(lines, node.graph, f"{prefix}__{node.name}", indent + "  ")
            lines.append(f"{indent}}}")
            continue
        lines.append(f'{indent}state "{_label(node.label)}" as {alias}')
        for p in node.params:
            lines.append(f"{indent}{alias} : {_label(p)}")
    if not any(n.kind == "start" for n in graph.nodes.values()):
        # SysML v2: actions without an incoming succession start when the owning action starts.
        for n in graph.nodes.values():
            if n.kind not in ("param", "done") and not any(e.dst == n.name and e.kind == "succession" for e in graph.edges):
                lines.append(f"{indent}[*] --> {nid(n.name)}")
    for e in graph.edges:
        src, dst = nid(e.src), nid(e.dst)
        if e.kind == "bind":
            node = graph.nodes.get(e.src)
            if node is not None and node.kind == "param" and node.label.startswith("out "):
                src, dst = dst, src
            lines.append(f"{indent}{src} -[dotted]-> {dst}")
        elif e.kind == "flow":
            lines.append(f"{indent}{src} -[dashed]-> {dst} : {_label(e.label)}")
        else:
            label = f"[{e.guard}]" if e.guard else (e.label if e.label else "")
            lines.append(f"{indent}{src} --> {dst}" + (f" : {_label(label)}" if label else ""))


def _act(parsed: ParsedSysML, proj: str) -> list[str]:
    graphs = action_graphs(parsed.model.tree)
    if not graphs:
        return [
            "@startuml",
            f"title Activity - {proj}",
            _THEME_HEADER,
            'note "Aucun enchaînement d\'actions dans le code SysML v2 : la vue d\'activité ne peut pas être dessinée." as empty_act',
            "@enduml",
        ]
    lines = ["@startuml", f"title Activity - {proj}", _THEME_HEADER, "hide empty description"]
    for gi, graph in enumerate(graphs):
        prefix = _alias(f"G{gi}_{graph.name}", "G")
        title = graph.name + (f" : {graph.owner.type}" if graph.owner.type and not graph.owner.is_def else "")
        lines.append(f'state "{_label(title)}" as {prefix} {{')
        _act_graph(lines, graph, prefix, "  ")
        lines.append("}")
    lines.append("@enduml")
    return lines


# --------------------------------------------------------------------------- SEQ view


def _seq(parsed: ParsedSysML, proj: str) -> list[str]:
    lines = ["@startuml", f"title Séquence - {proj}", _THEME_HEADER, "skinparam sequenceMessageAlign center"]
    graphs = sequence_graphs(parsed.model.tree)
    if not graphs:
        lines += ['note "Aucun message (message … from … to …) dans le code SysML v2." as empty_seq', "@enduml"]
        return lines
    for gi, g in enumerate(graphs):
        if len(graphs) > 1:
            lines.append(f"== {_label(g.name)} ==")
        names = [name for name, _ in g.lifelines]
        for name, type_name in g.lifelines:
            text = f"{name} : {type_name}" if type_name else name
            lines.append(f'participant "{_label(text)}" as {_alias(f"L{gi}_{name}", "L")}')
        for m in g.messages:
            src, dst = m.src.split(".")[0], m.dst.split(".")[0]
            for life in (src, dst):
                if life not in names:
                    names.append(life)
                    lines.append(f'participant "{_label(life)}" as {_alias(f"L{gi}_{life}", "L")}')
            text = f"{m.name} : {m.label}" if m.name and m.label else (m.name or m.label)
            lines.append(f'{_alias(f"L{gi}_{src}", "L")} -> {_alias(f"L{gi}_{dst}", "L")} : {_label(text)}')
    lines.append("@enduml")
    return lines


# --------------------------------------------------------------------------- PAR view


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
    if diagram_type == "general":
        lines = _general(parsed, proj)
    elif diagram_type == "context_bdd":
        lines = _bdd(parsed, proj)
    elif diagram_type in ("req", "uc"):
        lines = _req_diagram(parsed, proj)
    elif diagram_type == "stm":
        lines = _stm(parsed, proj, spec)
    elif diagram_type == "act":
        lines = _act(parsed, proj)
    elif diagram_type == "seq":
        lines = _seq(parsed, proj)
    elif diagram_type == "par":
        lines = _par(parsed, proj)
    else:
        lines = _ibd(parsed, proj)
    return "\n".join(lines)


def render_plantuml_to_png(puml_source: str, output_path: str, timeout_s: float = 15.0) -> tuple[bool, str]:
    """Render PlantUML to PNG via Kroki, then plantuml.com. Returns (ok, error message)."""
    headers = {"Content-Type": "text/plain; charset=utf-8", "User-Agent": "SysmEasy/3.0"}
    errors: list[str] = []
    puml_source = (
        puml_source.replace("\r", "")
        .replace("\t", "  ")
        .replace("\x00", "")
        .replace("«", "")
        .replace("»", "")
    )
    if not puml_source.startswith("@startuml"):
        puml_source = "@startuml\n" + puml_source
    if not puml_source.endswith("@enduml"):
        puml_source = puml_source.rstrip() + "\n@enduml"

    def http_error_detail(exc: urllib.error.HTTPError) -> str:
        try:
            body = exc.read().decode("utf-8", errors="replace").strip()
        except Exception:
            body = ""
        return f"HTTP {exc.code}" + (f" : {body[:180]}" if body else "")

    try:
        req = urllib.request.Request(_KROKI_URL, data=puml_source.encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            png_bytes = resp.read()
        if png_bytes.startswith(b"\x89PNG"):
            with open(output_path, "wb") as f:
                f.write(png_bytes)
            return True, ""
        errors.append("Kroki : réponse non PNG")
    except urllib.error.HTTPError as exc:
        errors.append(f"Kroki : {http_error_detail(exc)}")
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
    except urllib.error.HTTPError as exc:
        errors.append(f"PlantUML : {http_error_detail(exc)}")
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

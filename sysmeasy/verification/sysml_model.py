"""Structural reader used by the semantic checks (Agent 4 / Agent 6 layer 1) and the views.

ANTLR validates the grammar; this module projects the element tree of
`sysmeasy.verification.sysml_tree` onto what the checks need: part definitions and
assembly usages with their ports, sub-parts, references, multiplicities and links
(connect, interface, connection, flow), requirements and satisfy links, state machines
and action flows.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from sysmeasy.verification.sysml_tree import (
    Element,
    action_graphs,
    parse_tree,
    short_name,
    state_graphs,
    walk,
)


def _unquote(name: str) -> str:
    name = name.strip()
    return name[1:-1] if len(name) >= 2 and name[0] == name[-1] == "'" else name


def normalize_req_id(raw: str) -> str:
    """'REQ-01', REQ_01, req01 -> REQ-01 (leading zeros kept as written)."""
    name = _unquote(raw)
    m = re.fullmatch(r"(?i)req[-_ ]?(\d+)", name)
    return f"REQ-{m.group(1)}" if m else name


def _ascii(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", _unquote(name))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _ascii(name).lower())


_STOPWORDS = {"de", "d", "du", "des", "la", "le", "les", "l", "et", "un", "une", "au", "aux", "en", "a"}


def _ascii_tokens(name: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _ascii(name).lower())


def component_key(name: str) -> str:
    """Comparison key for a component name: accents, symbols and small words (de, d', et…) ignored."""
    return "".join(t for t in _ascii_tokens(name) if t not in _STOPWORDS)


def sysml_identifier(name: str) -> str:
    """Deterministic SysML identifier expected for a component: 'Alimentation & Gestion d'énergie' -> AlimentationGestionEnergie."""
    ident = "".join(t[:1].upper() + t[1:] for t in _ascii_tokens(name) if t not in _STOPWORDS)
    return ident if ident and not ident[0].isdigit() else f"C{ident}"


@dataclass
class PortDecl:
    name: str
    direction: str  # in | out | inout | "" (unspecified)
    type: str
    conjugated: bool = False


@dataclass
class Link:
    """A connect / interface / connection / flow between two feature paths of an assembly."""

    src: str
    dst: str
    kind: str = "connect"  # connect | interface | connection | allocation | flow
    type: str = ""

    @property
    def si(self) -> str:
        return self.src.split(".")[0]

    @property
    def sp(self) -> str:
        return self.src.split(".", 1)[1] if "." in self.src else ""

    @property
    def di(self) -> str:
        return self.dst.split(".")[0]

    @property
    def dp(self) -> str:
        return self.dst.split(".", 1)[1] if "." in self.dst else ""


@dataclass
class PartDef:
    """A `part def`, or a part usage that owns its own body (assembly usage)."""

    name: str
    doc: str = ""
    ports: dict[str, PortDecl] = field(default_factory=dict)
    parts: dict[str, str] = field(default_factory=dict)  # composite usage name -> type ("" if untyped)
    refs: dict[str, str] = field(default_factory=dict)  # `ref part` usage name -> type
    multiplicities: dict[str, str] = field(default_factory=dict)
    connections: list[Link] = field(default_factory=list)
    attributes: dict[str, str] = field(default_factory=dict)  # attribute name -> written value
    attribute_types: dict[str, str] = field(default_factory=dict)
    specializes: list[str] = field(default_factory=list)
    is_usage: bool = False
    type_name: str = ""  # for usages: their definition
    nested: dict[str, PartDef] = field(default_factory=dict)  # usages with a body, by usage name


@dataclass
class StateMachine:
    name: str
    states: list[str] = field(default_factory=list)
    initial: str | None = None
    transitions: list[tuple[str, str, str]] = field(default_factory=list)  # (src, trigger, dst)


@dataclass
class ActionFlow:
    name: str
    actions: list[str] = field(default_factory=list)
    successions: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class SysMLModel:
    package: str = ""
    doc: str = ""
    port_defs: list[str] = field(default_factory=list)
    part_defs: dict[str, PartDef] = field(default_factory=dict)
    part_usages: dict[str, PartDef] = field(default_factory=dict)  # top-level assembly usages
    requirements: dict[str, str] = field(default_factory=dict)  # REQ-id -> doc
    requirement_usages: dict[str, str] = field(default_factory=dict)  # usage name -> req def name
    satisfies: list[tuple[str, str]] = field(default_factory=list)  # (REQ-id, target)
    raw_satisfies: list[tuple[str, str]] = field(default_factory=list)  # (raw src, raw target)
    state_machines: list[StateMachine] = field(default_factory=list)
    action_flows: list[ActionFlow] = field(default_factory=list)
    top_usages: dict[str, str] = field(default_factory=dict)  # `part system : Sys;` outside part defs
    definitions: dict[str, str] = field(default_factory=dict)  # every named definition -> kind
    usage_names: set[str] = field(default_factory=set)
    port_items: dict[str, dict[str, str]] = field(default_factory=dict)  # port def -> {item: direction}
    tree: Element = field(default_factory=lambda: Element("root"))

    def assemblies(self) -> list[PartDef]:
        found = [p for p in self.part_defs.values() if p.parts]
        stack = list(self.part_usages.values())
        while stack:
            usage = stack.pop(0)
            if usage.parts:
                found.append(usage)
            stack.extend(usage.nested.values())
        return found

    def root(self) -> PartDef | None:
        """Top-level assembly: a top-level usage with a body, else an assembly used by no other."""
        top = [u for u in self.part_usages.values() if u.parts]
        if top:
            return max(top, key=lambda a: len(a.parts))
        defs = [p for p in self.part_defs.values() if p.parts]
        if not defs:
            return None
        used = {t for p in self.part_defs.values() for t in p.parts.values()}
        roots = [a for a in defs if a.name not in used]
        for name in self.top_usages.values():
            for a in roots:
                if a.name == name:
                    return a
        candidates = roots or defs
        return max(candidates, key=lambda a: len(a.parts))

    def type_of(self, assembly: PartDef, usage: str) -> PartDef | None:
        """Definition (or own body) behind a sub-part usage of an assembly."""
        if usage in assembly.nested:
            return assembly.nested[usage]
        type_name = assembly.parts.get(usage) or assembly.refs.get(usage, "")
        return self.part_defs.get(short_name(type_name)) if type_name else None


def _ports_of(el: Element) -> dict[str, PortDecl]:
    ports: dict[str, PortDecl] = {}
    for c in el.children:
        if c.kind == "port" and not c.is_def and c.name:
            raw = c.type
            ports[c.name] = PortDecl(c.name, c.direction, short_name(raw), raw.startswith("~"))
    return ports


def _links_of(el: Element) -> list[Link]:
    links: list[Link] = []
    for r in el.relations:
        if r.kind == "connect" and r.src and r.dst:
            links.append(Link(r.src, r.dst, r.connector or "connect", short_name(r.label) if r.label else ""))
        elif r.kind == "flow" and r.src and r.dst:
            links.append(Link(r.src, r.dst, "flow", short_name(r.label) if r.label else ""))
    return links


def _part_from(el: Element, name: str, *, is_usage: bool) -> PartDef:
    pd = PartDef(name=name, doc=el.doc, is_usage=is_usage, type_name=short_name(el.type) if is_usage else "")
    pd.specializes = [short_name(s) for s in el.specializes]
    pd.ports = _ports_of(el)
    for c in el.children:
        if c.kind == "part" and not c.is_def and c.name:
            target = pd.refs if c.is_ref else pd.parts
            target[c.name] = short_name(c.type) if c.type else ""
            if c.multiplicity:
                pd.multiplicities[c.name] = c.multiplicity
            if c.children or c.relations:
                pd.nested[c.name] = _part_from(c, f"{name}.{c.name}", is_usage=True)
        elif c.kind in ("attribute", "feature") and c.name and not c.direction:
            if c.value:
                pd.attributes[c.name] = c.value
            if c.type:
                pd.attribute_types[c.name] = c.type
    pd.connections = _links_of(el)
    return pd


def _top_level_parts(root: Element) -> list[Element]:
    found: list[Element] = []
    stack = list(root.children)
    while stack:
        el = stack.pop(0)
        if el.kind == "package":
            stack.extend(el.children)
        elif el.kind == "part" and not el.is_def:
            found.append(el)
    return found


def _first_doc(root: Element) -> str:
    for el, _ in walk(root):
        if el.doc:
            return el.doc
    return ""


def parse_model(code: str) -> SysMLModel:
    tree = parse_tree(code or "")
    model = SysMLModel(tree=tree)
    pkg = next((el for el, _ in walk(tree) if el.kind == "package"), None)
    if pkg is not None:
        model.package = pkg.name
    model.doc = (pkg.doc if pkg is not None and pkg.doc else "") or _first_doc(tree)

    raw_satisfy_pairs: list[tuple[str, str]] = []
    for el, _parent in walk(tree):
        if el.is_def and el.name:
            model.definitions.setdefault(el.name, el.kind)
            if el.kind == "port":
                model.port_defs.append(el.name)
                model.port_items[el.name] = {c.name: c.direction for c in el.children if c.name and c.direction}
            elif el.kind == "part" and el.name not in model.part_defs:
                model.part_defs[el.name] = _part_from(el, el.name, is_usage=False)
            elif el.kind == "requirement":
                model.requirements[normalize_req_id(el.name)] = el.doc
        elif el.name and el.kind not in ("feature", "package", "root"):
            model.usage_names.add(el.name)
            if el.kind == "requirement":
                model.requirement_usages[el.name] = short_name(el.type) if el.type else ""
        for r in el.relations:
            if r.kind == "satisfy" and r.src:
                raw_satisfy_pairs.append((r.src, r.dst))

    for raw_src, raw_dst in raw_satisfy_pairs:
        model.raw_satisfies.append((raw_src, raw_dst))
        resolved_req = model.requirement_usages.get(_unquote(raw_src)) or raw_src
        model.satisfies.append((normalize_req_id(resolved_req), raw_dst))

    for el in _top_level_parts(tree):
        if el.name:
            model.top_usages[el.name] = short_name(el.type) if el.type else ""
            if el.children or el.relations:
                model.part_usages[el.name] = _part_from(el, el.name, is_usage=True)

    for g in state_graphs(tree):
        model.state_machines.append(StateMachine(
            name=g.name, states=list(g.states), initial=g.initial,
            transitions=[(t.src, t.label, t.dst) for t in g.transitions],
        ))
    for g in action_graphs(tree):
        model.action_flows.append(ActionFlow(
            name=g.name,
            actions=g.action_names,
            successions=[(e.src, e.dst) for e in g.edges if e.kind != "bind"],
        ))
    return model

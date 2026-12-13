"""Deterministic semantic checks on a SysML v2 model (Agent 4 / Agent 6 layer 1).

Each check only reports; it never edits the model. Errors block finalization,
warnings are shown to the agents and to the user.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from sysmeasy.verification.sysml_model import (
    PartDef,
    PortDecl,
    SysMLModel,
    _unquote,
    component_key,
    normalize_name,
    normalize_req_id,
    parse_model,
    sysml_identifier,
)


@dataclass(frozen=True)
class Issue:
    code: str
    element: str
    message: str
    fix: str = ""


@dataclass
class SemanticReport:
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    missing_requirement_defs: list[str] = field(default_factory=list)
    missing_satisfy: list[str] = field(default_factory=list)
    missing_components: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": [asdict(i) for i in self.errors],
            "warnings": [asdict(i) for i in self.warnings],
            "missing_requirement_defs": self.missing_requirement_defs,
            "missing_satisfy": self.missing_satisfy,
            "missing_components": self.missing_components,
        }


def _attr(obj: Any, key: str) -> Any:
    return getattr(obj, key) if hasattr(obj, key) else obj.get(key)


def _check_traceability(model: SysMLModel, requirements: Iterable[Any], components: Iterable[Any], rep: SemanticReport) -> None:
    req_ids = [str(_attr(r, "id")) for r in requirements]
    satisfied = {req for req, _ in model.satisfies}
    for rid in req_ids:
        if rid not in model.requirements:
            rep.missing_requirement_defs.append(rid)
            rep.errors.append(Issue("REQ-DEF-MISSING", rid, f"Aucune `requirement def` correspondant à {rid} dans le modèle.",
                                    f"Ajouter `requirement def REQ_XX {{ doc /* texte de l'exigence */ }}` puis son usage `requirement reqxx : REQ_XX;`."))
        if rid not in satisfied:
            rep.missing_satisfy.append(rid)
            rep.errors.append(Issue("REQ-SAT-MISSING", rid, f"L'exigence {rid} n'est satisfaite par aucun élément.",
                                    f"Créer les usages requis puis ajouter `satisfy reqxx by systemAssemblyInstance;`, sans relier directement deux définitions."))
    for rid in model.requirements:
        if req_ids and rid not in req_ids:
            rep.warnings.append(Issue("REQ-UNKNOWN", rid, f"{rid} est dans le modèle mais pas dans Input1."))
    for req_usage, req_type in model.requirement_usages.items():
        if req_type and req_type not in model.definitions:
            rep.errors.append(Issue(
                "REQ-TYPE-UNKNOWN", req_usage,
                f"`requirement {req_usage} : {req_type}` référence une `requirement def` inexistante.",
                f"Utiliser le nom exact de la `requirement def` déclarée (ex. `REQ_01`) ou déclarer `requirement def {req_type}`.",
            ))

    usage_targets = model.usage_names | set(model.top_usages)
    for raw_src, target in model.raw_satisfies:
        src_name = _unquote(raw_src)
        rid = normalize_req_id(model.requirement_usages.get(src_name) or raw_src)
        if src_name not in model.requirement_usages and model.definitions.get(src_name) == "requirement":
            rep.errors.append(Issue(
                "SAT-REQ-IS-DEF", src_name,
                f"`satisfy {raw_src} by {target}` utilise la `requirement def` au lieu d'un usage.",
                f"Déclarer `requirement reqXX : {src_name};` puis écrire `satisfy reqXX by {target};`.",
            ))
        if target:
            target_root = target.split(".")[0]
            if target_root not in usage_targets:
                if target_root in model.definitions:
                    rep.errors.append(Issue(
                        "SAT-TARGET-IS-DEF", rid,
                        f"`satisfy '{rid}' by {target}` vise une définition (`{model.definitions[target_root]} def`), pas un usage (`Feature`).",
                        f"Déclarer un usage (ex. `part systemInstance : {target_root};`) puis écrire `satisfy ... by systemInstance;`.",
                    ))
                else:
                    rep.errors.append(Issue("SAT-TARGET-UNKNOWN", rid, f"`satisfy '{rid}' by {target}` vise un élément inexistant."))

    element_keys = {
        key
        for name, kind in model.definitions.items()
        if kind != "requirement"
        for key in (normalize_name(name), component_key(name))
    } | {key for name in model.usage_names for key in (normalize_name(name), component_key(name))}
    for comp in components:
        name = str(_attr(comp, "name"))
        expected = sysml_identifier(name)
        if normalize_name(name) not in element_keys and component_key(name) not in element_keys:
            rep.missing_components.append(name)
            rep.errors.append(Issue(
                "COMP-MISSING", name,
                f"Le composant « {name} » d'Input1 n'a pas de définition dans le modèle.",
                f"Déclarer exactement `part def {expected}` (ou `item def` / `attribute def` / `action def` "
                f"{expected} selon sa nature) et l'utiliser là où la source le place.",
            ))


def _ports_of(model: SysMLModel, target: PartDef | None) -> dict[str, PortDecl]:
    if target is None:
        return {}
    ports: dict[str, PortDecl] = {}
    for name in (target.type_name, *target.specializes):
        base = model.part_defs.get(name)
        if base is not None and base is not target:
            ports.update(base.ports)
    ports.update(target.ports)
    return ports


def _subparts_of(model: SysMLModel, target: PartDef | None) -> set[str]:
    if target is None:
        return set()
    names = set(target.parts) | set(target.refs)
    base = model.part_defs.get(target.type_name)
    if base is not None:
        names |= set(base.parts) | set(base.refs)
    return names


def _has_directed_ports(model: SysMLModel) -> bool:
    return any(p.direction in ("in", "out") for pdef in model.part_defs.values() for p in pdef.ports.values())


def _check_structure(model: SysMLModel, rep: SemanticReport) -> None:
    root = model.root()
    if len(model.part_defs) >= 2 and root is None:
        issue = Issue(
            "STRUCT-NO-ROOT", model.package or "package",
            "Aucun bloc système ne compose les sous-systèmes : la hiérarchie (BDD) et l'assemblage (IBD) sont impossibles.",
            "Ajouter `part def <Système> { part a : A; part b : B; ... connect ... }`.",
        )
        # Directed ports only make sense once an assembly connects them; a library of
        # definitions (specialization, composite ports, items) is a valid model on its own.
        (rep.errors if _has_directed_ports(model) else rep.warnings).append(issue)
        return

    used_types = {t for a in model.assemblies() for t in (*a.parts.values(), *a.refs.values())}
    used_types |= set(model.top_usages.values())
    used_types |= {s for p in model.part_defs.values() for s in p.specializes}
    for p in model.part_defs.values():
        if not p.parts and p.name not in used_types and root is not None:
            rep.warnings.append(Issue("STRUCT-ORPHAN", p.name, f"`part def {p.name}` n'est utilisé dans aucun assemblage."))

    for uname, utype in model.top_usages.items():
        if utype and utype not in model.definitions:
            rep.errors.append(Issue("PART-TYPE-UNKNOWN", uname, f"`part {uname} : {utype}` utilise un type non défini."))

    for assembly in model.assemblies():
        for usage, type_name in (*assembly.parts.items(), *assembly.refs.items()):
            if type_name and type_name not in model.definitions:
                rep.errors.append(Issue("PART-TYPE-UNKNOWN", f"{assembly.name}.{usage}",
                                        f"`part {usage} : {type_name}` utilise un type non défini."))
        _check_connections(model, assembly, rep, is_root=assembly is root)


@dataclass(frozen=True)
class _End:
    inst: str
    port: PortDecl | None = None
    boundary: bool = False


def _resolve_end(model: SysMLModel, assembly: PartDef, path: str, label: str, role: str,
                 rep: SemanticReport) -> _End | None:
    segments = path.split(".")
    inst = segments[0]
    own_ports = _ports_of(model, assembly)
    if inst in own_ports and inst not in assembly.parts:
        return _End(inst, own_ports[inst], boundary=True)
    if inst not in assembly.parts and inst not in assembly.refs:
        rep.errors.append(Issue("CONN-UNKNOWN-PART", label, f"`{inst}` n'est pas une partie de {assembly.name}."))
        return None
    if len(segments) == 1:
        return _End(inst)
    target = model.type_of(assembly, inst)
    ports = _ports_of(model, target)
    feature = segments[1]
    if feature in ports:
        return _End(inst, ports[feature])
    if target is None or feature in _subparts_of(model, target):
        return _End(inst)
    type_name = assembly.parts.get(inst) or assembly.refs.get(inst) or inst
    rep.errors.append(Issue("CONN-UNKNOWN-PORT", label, f"Le port `{feature}` n'existe pas sur `{type_name}` ({role})."))
    return None


def _ports_compatible(model: SysMLModel, a: PortDecl, b: PortDecl) -> bool:
    if a.type == b.type:
        return True
    items_a, items_b = model.port_items.get(a.type, {}), model.port_items.get(b.type, {})
    opposite = {("out", "in"), ("in", "out"), ("inout", "inout")}
    return bool(items_a) and items_a.keys() == items_b.keys() and all(
        (items_a[k], items_b[k]) in opposite for k in items_a
    )


def _check_connections(model: SysMLModel, assembly: PartDef, rep: SemanticReport, *, is_root: bool) -> None:
    connected: set[str] = set()
    fan_in: dict[tuple[str, str], list[str]] = defaultdict(list)
    used_ports: set[tuple[str, str]] = set()

    for link in assembly.connections:
        label = f"{link.src} -> {link.dst}"
        if link.si == link.di:
            rep.errors.append(Issue(
                "CONN-SELF", label, f"`{link.si}` est relié à lui-même : un flux doit aller d'une partie vers une autre.",
                "Relier ce port à la partie qui consomme ou fournit réellement le flux.",
            ))
        src = _resolve_end(model, assembly, link.src, label, "source", rep)
        dst = _resolve_end(model, assembly, link.dst, label, "cible", rep)
        for end in (src, dst):
            if end is not None and not end.boundary:
                connected.add(end.inst)
                if end.port is not None:
                    used_ports.add((end.inst, end.port.name))
        if src is None or dst is None or src.port is None or dst.port is None or src.boundary or dst.boundary:
            continue
        if link.kind == "flow":
            continue
        if src.port.direction == "in" or dst.port.direction == "out":
            rep.errors.append(Issue("CONN-DIRECTION", label,
                                    f"Sens incohérent : {link.src} est `{src.port.direction or '?'}` et {link.dst} est `{dst.port.direction or '?'}`.",
                                    "Un flux va d'un port `out` vers un port `in`."))
        if not _ports_compatible(model, src.port, dst.port):
            rep.errors.append(Issue("CONN-TYPE", label, f"Types de ports différents : {src.port.type} → {dst.port.type}."))
        if dst.port.direction == "in":
            fan_in[(dst.inst, dst.port.name)].append(link.src)

    for (di, dp), sources in fan_in.items():
        if len(sources) > 1:
            rep.errors.append(Issue(
                "CONN-FANIN", f"{di}.{dp}",
                f"Le port d'entrée {di}.{dp} reçoit plusieurs flux ({', '.join(sources)}).",
                "Donner à chaque flux entrant son propre port `in` (ex. p_cmd_in, p_sensor_in).",
            ))

    if is_root and len(assembly.parts) >= 2:
        for usage in assembly.parts:
            if usage in connected:
                continue
            if _ports_of(model, model.type_of(assembly, usage)):
                rep.errors.append(Issue(
                    "IBD-ISOLATED", f"{assembly.name}.{usage}",
                    f"La partie `{usage}` déclare des ports mais n'est reliée à aucune autre dans {assembly.name}.",
                    "Ajouter le flux (énergie, signal, effort mécanique…) qui la relie au reste du système, "
                    "ou retirer ses ports si la source ne décrit aucun échange.",
                ))
            else:
                rep.warnings.append(Issue(
                    "STRUCT-COMPOSITION-ONLY", f"{assembly.name}.{usage}",
                    f"La partie `{usage}` n'apparaît que par composition (aucun échange décrit).",
                ))
    for usage in assembly.parts:
        if usage not in connected:
            continue
        for port in _ports_of(model, model.type_of(assembly, usage)):
            if (usage, port) not in used_ports:
                rep.warnings.append(Issue("PORT-UNUSED", f"{usage}.{port}", f"Le port {usage}.{port} n'est connecté à rien."))


def _check_behaviour(model: SysMLModel, rep: SemanticReport) -> None:
    for sm in model.state_machines:
        if len(sm.states) >= 2 and not sm.transitions:
            rep.errors.append(Issue(
                "STM-NO-TRANSITION", sm.name,
                f"`state def {sm.name}` déclare {len(sm.states)} états mais aucune transition.",
                "Ajouter `transition <nom> first <A> accept <Déclencheur> then <B>;` pour chaque changement d'état.",
            ))
            continue
        declared = set(sm.states) | {"done"}
        for src, trig, dst in sm.transitions:
            for s in (src, dst):
                if s not in declared:
                    rep.errors.append(Issue("STM-UNKNOWN-STATE", f"{sm.name}.{s}", f"La transition {src} → {dst} utilise l'état non déclaré `{s}`."))
        if not sm.transitions or sm.initial is None:
            continue
        reachable, frontier = {sm.initial}, [sm.initial]
        while frontier:
            cur = frontier.pop()
            for src, _trig, dst in sm.transitions:
                if src == cur and dst not in reachable:
                    reachable.add(dst)
                    frontier.append(dst)
        for s in sm.states:
            if s not in reachable:
                rep.errors.append(Issue("STM-UNREACHABLE", f"{sm.name}.{s}", f"L'état `{s}` n'est atteignable depuis `{sm.initial}` par aucune transition."))
            if not any(src == s for src, _t, _d in sm.transitions):
                rep.warnings.append(Issue("STM-DEADEND", f"{sm.name}.{s}", f"Aucune transition ne sort de l'état `{s}`."))
        for src, trig, dst in sm.transitions:
            if not trig:
                rep.warnings.append(Issue("STM-NO-TRIGGER", f"{sm.name}.{src}->{dst}", f"La transition {src} → {dst} n'a pas de déclencheur (`accept`)."))

    for af in model.action_flows:
        if len(af.actions) >= 2 and not af.successions:
            rep.errors.append(Issue("ACT-NO-FLOW", af.name, f"`action def {af.name}` liste des actions sans ordre (`first a then b;`)."))


def check_model_semantics(sysml_code: str, requirements: Iterable[Any] = (), components: Iterable[Any] = ()) -> SemanticReport:
    model = parse_model(sysml_code)
    rep = SemanticReport()
    _check_traceability(model, list(requirements), list(components), rep)
    _check_structure(model, rep)
    _check_behaviour(model, rep)
    return rep

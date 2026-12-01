"""Deterministic semantic checks on a SysML v2 model (Agent 4 / Agent 6 layer 1).

Each check only reports; it never edits the model. Errors block finalization,
warnings are shown to the agents and to the user.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from sysmeasy.verification.sysml_model import SysMLModel, component_key, normalize_name, parse_model, sysml_identifier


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
            rep.errors.append(Issue("REQ-DEF-MISSING", rid, f"Aucune `requirement def '{rid}'` dans le modèle.",
                                    f"Ajouter `requirement def '{rid}' {{ doc /* texte de l'exigence */ }}`."))
        if rid not in satisfied:
            rep.missing_satisfy.append(rid)
            rep.errors.append(Issue("REQ-SAT-MISSING", rid, f"L'exigence {rid} n'est satisfaite par aucun élément.",
                                    f"Ajouter `satisfy '{rid}' by <bloc qui la réalise>;`."))
    for rid in model.requirements:
        if req_ids and rid not in req_ids:
            rep.warnings.append(Issue("REQ-UNKNOWN", rid, f"{rid} est dans le modèle mais pas dans Input1."))
    for rid, target in model.satisfies:
        if target and target.split(".")[0] not in model.part_defs and target not in model.top_usages:
            rep.errors.append(Issue("SAT-TARGET-UNKNOWN", rid, f"`satisfy '{rid}' by {target}` vise un élément inexistant."))

    part_keys = {normalize_name(n) for n in model.part_defs}
    for comp in components:
        name = str(_attr(comp, "name"))
        expected = sysml_identifier(name)
        if normalize_name(name) not in part_keys and component_key(name) not in part_keys:
            rep.missing_components.append(name)
            rep.errors.append(Issue(
                "COMP-MISSING", name,
                f"Le composant « {name} » d'Input1 n'a pas de `part def`.",
                f"Déclarer exactement `part def {expected} {{ ... }}` et l'utiliser dans le bloc système.",
            ))


def _check_structure(model: SysMLModel, rep: SemanticReport) -> None:
    leaf_defs = [p for p in model.part_defs.values() if not p.parts]
    root = model.root()
    if len(model.part_defs) >= 2 and root is None:
        rep.errors.append(Issue(
            "STRUCT-NO-ROOT", model.package or "package",
            "Aucun bloc système ne compose les sous-systèmes : la hiérarchie (BDD) et l'assemblage (IBD) sont impossibles.",
            "Ajouter `part def <Système> { part a : A; part b : B; ... connect ... }`.",
        ))
        return
    if root is None:
        return

    used_types = {t for p in model.part_defs.values() for t in p.parts.values()}
    for p in leaf_defs:
        if p.name not in used_types:
            rep.warnings.append(Issue("STRUCT-ORPHAN", p.name, f"`part def {p.name}` n'est utilisé dans aucun assemblage."))

    for assembly in model.assemblies():
        for usage, type_name in assembly.parts.items():
            if type_name not in model.part_defs:
                rep.errors.append(Issue("PART-TYPE-UNKNOWN", f"{assembly.name}.{usage}",
                                        f"`part {usage} : {type_name}` utilise un type non défini."))
        _check_connections(model, assembly, rep, is_root=assembly is root)


def _check_connections(model: SysMLModel, assembly: Any, rep: SemanticReport, *, is_root: bool) -> None:
    connected: set[str] = set()
    fan_in: dict[tuple[str, str], list[str]] = defaultdict(list)
    used_ports: set[tuple[str, str]] = set()

    for si, sp, di, dp in assembly.connections:
        label = f"{si}.{sp} -> {di}.{dp}"
        if si == di:
            rep.errors.append(Issue(
                "CONN-SELF", label, f"`{si}` est relié à lui-même : un flux doit aller d'une partie vers une autre.",
                "Relier ce port à la partie qui consomme ou fournit réellement le flux.",
            ))
        ends = []
        for inst, port, role in ((si, sp, "source"), (di, dp, "cible")):
            type_name = assembly.parts.get(inst)
            if type_name is None:
                rep.errors.append(Issue("CONN-UNKNOWN-PART", label, f"`{inst}` n'est pas une partie de {assembly.name}."))
                ends.append(None)
                continue
            pdef = model.part_defs.get(type_name)
            decl = pdef.ports.get(port) if pdef else None
            if decl is None:
                rep.errors.append(Issue("CONN-UNKNOWN-PORT", label, f"Le port `{port}` n'existe pas sur `{type_name}` ({role})."))
                ends.append(None)
                continue
            ends.append(decl)
            used_ports.add((inst, port))
        connected.update({si, di})
        src, dst = ends
        if src is None or dst is None:
            continue
        if src.direction == "in" or dst.direction == "out":
            rep.errors.append(Issue("CONN-DIRECTION", label,
                                    f"Sens incohérent : {si}.{sp} est `{src.direction or '?'}` et {di}.{dp} est `{dst.direction or '?'}`.",
                                    "Un flux va d'un port `out` vers un port `in`."))
        if src.type != dst.type:
            rep.errors.append(Issue("CONN-TYPE", label, f"Types de ports différents : {src.type} → {dst.type}."))
        fan_in[(di, dp)].append(f"{si}.{sp}")

    for (di, dp), sources in fan_in.items():
        if len(sources) > 1:
            rep.errors.append(Issue(
                "CONN-FANIN", f"{di}.{dp}",
                f"Le port d'entrée {di}.{dp} reçoit plusieurs flux ({', '.join(sources)}).",
                "Donner à chaque flux entrant son propre port `in` (ex. p_cmd_in, p_sensor_in).",
            ))

    if is_root and len(assembly.parts) >= 2:
        for usage in assembly.parts:
            if usage not in connected:
                rep.errors.append(Issue(
                    "IBD-ISOLATED", f"{assembly.name}.{usage}",
                    f"La partie `{usage}` n'est reliée à aucune autre dans {assembly.name}.",
                    "Ajouter le flux (énergie, signal, effort mécanique…) qui la relie au reste du système.",
                ))
    for usage, type_name in assembly.parts.items():
        pdef = model.part_defs.get(type_name)
        if not pdef:
            continue
        for port in pdef.ports:
            if (usage, port) not in used_ports and usage in connected:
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
        declared = set(sm.states)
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

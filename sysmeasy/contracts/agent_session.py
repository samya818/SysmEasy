"""Stateful multi-agent chat session.

Agent 7 (orchestrator) is a Gemini tool-calling loop whose tools are the other agents:
Agent 2 (elicitation), Agent 3 (modeling, checked by Agent 4) and Agent 6 (review),
plus deterministic tools (Agent 5 budgets, diagram checks, PDF report).
The rules that matter are enforced in code (finalization gate), not only in prompts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import ValidationError

from sysmeasy.agents.elicitation import run_elicitation
from sysmeasy.agents.modeler import run_modeler
from sysmeasy.agents.reviewer import run_reviewer
from sysmeasy.contracts.agent_loop import AgentLoopResult, run_agent_loop
from sysmeasy.contracts.gemini_tools_client import GeminiToolsClient
from sysmeasy.contracts.input1_v3 import Component, Input1, Requirement
from sysmeasy.elicitation.specification_gap_detector import review_specification
from sysmeasy.livrable2_pipeline import Livrable2Result
from sysmeasy.methodology.diagram_renderer import parse_sysml_code, render_selected_diagrams
from sysmeasy.methodology.diagram_selector import VALID_DIAGRAM_TYPES, DiagramPlan, DiagramSpec
from sysmeasy.validation.antlr_compiler import check_sysml_syntax
from sysmeasy.verification.numeric_provenance import find_ungrounded_numeric_claims
from sysmeasy.verification.semantic_checks import check_model_semantics
from sysmeasy.verification.sysml_tree import sequence_graphs, walk

ORCHESTRATOR = "Agent 7 (orchestrateur)"

SYSTEM_PROMPT = """Tu es l'Agent 7 de SysmEasy, l'orchestrateur d'une équipe d'agents d'ingénierie système (SysML v2).
Tu n'écris jamais le modèle toi-même : tu délègues et tu décides de la suite.

Déroulé (respecte strictement cet ordre, n'appelle jamais `run_reviewer` avant `run_elicitation` et `run_modeler`) :
1. `run_elicitation` (Agent 2) construit Input1. S'il renvoie `needs_user`, pose ses questions à l'utilisateur avec `ask_user` (une seule question regroupée), puis relance `run_elicitation` après la réponse.
2. `run_modeler` (Agent 3, contrôlé par l'Agent 4) écrit le modèle. S'il échoue, relance-le avec les erreurs restantes en `instructions`.
3. `run_reviewer` (Agent 6) relit le modèle validé par l'Agent 4. Si `non_conforme`, relance `run_modeler` avec les problèmes cités en `instructions`, puis `run_reviewer`. Au bout de 3 cycles sans succès, arrête-toi et explique précisément ce qui bloque (arrêt lucide).
4. `compute_physics` seulement si Input1 ou la source donnent des masses / puissances chiffrées.
5. `generate_pdf_report` avec 1 à 4 vues (appuie-toi sur `available_views` renvoyé par `run_modeler`). Choisis d'abord la vue principale : celle qui montre, complet, le cœur de ce que décrit la source, comme un ingénieur le dessinerait :
   - `general` affiche uniquement des boîtes statiques (définitions, usages, ports, connexions) : il ne dessine ni les flèches `first/then`, ni les gardes `decide/if`, ni les transitions d'états ;
   - enchaînement d'actions, décisions, boucles, calculs pas à pas ou échanges temporels -> `act` en vue principale ;
   - états / modes -> `stm` en vue principale ; messages entre participants -> `seq` ; parties assemblées qui échangent par connexions ou flux -> `ibd` ; structure multi-blocs / spécialisation -> `general` ou `context_bdd` ; exigences paramétrées -> `req`.
   N'ajoute une vue secondaire que si elle montre une information absente de la vue principale (`req` si des exigences et `satisfy` complètent la vue comportementale/structurelle, `par` uniquement pour les budgets numériques essentiels, `general` seulement s'il y a plusieurs blocs ou relations structurelles non montrés par la vue principale). Une vue complète vaut mieux que plusieurs vues redondantes. Utilise `validate_diagram` en cas de doute.
   Si l'utilisateur demande explicitement une vue unique ou un diagramme unique, retourne exactement 1 élément dans `diagrams`.
   Si une vue est déjà suffisante pour représenter toute l'information demandée, n'en ajoute pas d'autres pour paraître plus complet.
   Sinon, choisis 1 à 4 vues selon le contenu validé ; ne complète jamais artificiellement un plan pour atteindre 2 vues.
   N'utilise pas une règle fondée sur des mots-clés ou des exemples ; analyse la sémantique du cahier des charges et du modèle validé.
   Ne fais pas passer une opération algorithmique pour une architecture matérielle.
   Ne crée pas de modes ou d'étapes pour enrichir le modèle.
   Toute vue doit représenter uniquement le modèle validé existant. Pour ACT, utilise uniquement les actions réelles ; pour STM, les états réels.
6. Pour une modification demandée par l'utilisateur : `run_elicitation` avec la demande en `instructions` (nouvelle version d'Input1), puis `run_modeler` avec « évolution : ne modifier que les blocs concernés », puis la revue.

Dans ta réponse finale, cite uniquement les valeurs renvoyées par les outils. Réponds en français clair et concis."""

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "ask_user",
        "description": "Pose une question à l'utilisateur et met la session en pause jusqu'à sa réponse.",
        "parameters": {"type": "OBJECT", "properties": {"question": {"type": "STRING"}}, "required": ["question"]},
    },
    {
        "name": "run_elicitation",
        "description": "Agent 2 : construit ou met à jour Input1 à partir de la source et des réponses utilisateur.",
        "parameters": {"type": "OBJECT", "properties": {"instructions": {"type": "STRING"}}},
    },
    {
        "name": "run_modeler",
        "description": "Agent 3 : écrit / corrige le modèle SysML v2 jusqu'à acceptation par l'Agent 4.",
        "parameters": {"type": "OBJECT", "properties": {"instructions": {"type": "STRING"}}},
    },
    {
        "name": "run_reviewer",
        "description": "Agent 6 : revue sémantique indépendante du modèle actuel.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "compute_physics",
        "description": "Agent 5 : masse totale, puissance totale et autonomie. Une valeur manquante rend le bilan « incomplet ».",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "components": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {"name": {"type": "STRING"}, "mass_kg": {"type": "NUMBER"}, "power_w": {"type": "NUMBER"}},
                        "required": ["name"],
                    },
                },
                "battery_wh": {"type": "NUMBER"},
            },
            "required": ["components"],
        },
    },
    {
        "name": "validate_diagram",
        "description": "Indique si une vue peut être dessinée fidèlement à partir du modèle actuel.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"diagram_type": {"type": "STRING", "description": "general, context_bdd, req, ibd, stm, act, seq, par ou uc."}},
            "required": ["diagram_type"],
        },
    },
    {
        "name": "generate_pdf_report",
        "description": "Génère le rapport PDF (1 à 4 vues, la vue principale en premier). Refusé tant que le modèle n'a pas passé l'Agent 4 et l'Agent 6.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "methodology": {"type": "STRING", "description": "MagicGrid, HarmonySE ou ARCADIA."},
                "diagrams": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "type": {"type": "STRING"},
                            "title": {"type": "STRING"},
                            "comment": {"type": "STRING"},
                            "layout_direction": {"type": "STRING"},
                        },
                        "required": ["type", "title", "comment"],
                    },
                },
            },
            "required": ["methodology", "diagrams"],
        },
    },
]


# tool -> (receiver shown in the flow view, is it a verification step?)
_FLOW_TARGETS: dict[str, tuple[str, bool]] = {
    "run_elicitation": ("Agent 2 (élicitation)", False),
    "run_modeler": ("Agent 3 (modélisation)", False),
    "run_reviewer": ("Agent 6 (revue)", True),
    "check_sysml": ("Agent 4 (vérificateur)", True),
    "compute_physics": ("Agent 5 (bilans)", True),
    "validate_diagram": ("Contrôle des vues", True),
    "generate_pdf_report": ("Porte de finalisation + PDF", True),
    "save_input1": ("Contrat Input1", False),
    "request_clarification": ("Agent 7 (orchestrateur)", False),
    "submit_review": ("Agent 7 (orchestrateur)", True),
    "ask_user": ("Utilisateur", False),
}


def _short(text: Any, limit: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _summarize_result(tool: str, result: dict[str, Any]) -> tuple[str, list[str]]:
    """One-line outcome and the rule codes behind it, for the sidebar flow view."""
    codes: list[str] = []
    if tool == "check_sysml":
        sem = result.get("semantic", {})
        codes = list(dict.fromkeys(e["code"] for e in sem.get("errors", [])))
        claims = result.get("ungrounded_numeric_claims", [])
        parts = ["syntaxe OK" if result.get("syntax_ok") else f"syntaxe : {len(result.get('syntax_errors', []))} erreur(s)"]
        parts.append(f"structure/traçabilité : {len(sem.get('errors', []))} erreur(s)")
        parts.append(f"nombres non justifiés : {len(claims)}")
        if claims:
            codes.append("NOMBRE-NON-JUSTIFIÉ")
        return " · ".join(parts), codes
    if tool == "run_elicitation":
        if result.get("status") == "saved":
            return f"Input1 v{result.get('input1_version')} : {len(result.get('requirements', []))} exigences, {len(result.get('components', []))} composants", codes
        if result.get("status") == "needs_user":
            return f"{len(result.get('questions', []))} question(s) à poser à l'utilisateur", codes
        return _short(result.get("message", "Input1 non enregistré")), codes
    if tool == "run_modeler":
        if result.get("ok"):
            return f"modèle accepté par l'Agent 4 en {result.get('steps_used')} étape(s)", codes
        remaining = result.get("remaining_errors", [])
        codes = [r.split(" ", 1)[0] for r in remaining if r and r.split(" ", 1)[0].isupper()][:6]
        return f"modèle non accepté : {len(remaining)} erreur(s) restante(s)", codes
    if tool == "run_reviewer":
        issues = result.get("issues", [])
        det = result.get("deterministic_errors", [])
        text = f"verdict {result.get('verdict', '?')} · {len(issues)} remarque(s) Agent 6 · {len(det)} erreur(s) Agent 4"
        codes = [i.get("req_id") or i.get("element", "") for i in issues if i.get("blocking")][:6]
        return text, [c for c in codes if c]
    if tool == "submit_review":
        return ("revue enregistrée" if result.get("ok") else _short(result.get("error", "revue refusée"))), codes
    if tool == "save_input1":
        if result.get("ok"):
            return f"contrat Input1 v{result.get('version')} validé (Pydantic)", codes
        return _short(result.get("error") or result.get("errors") or "contrat refusé"), codes
    if tool == "compute_physics":
        if result.get("status") == "complet":
            return "bilan complet", codes
        return f"bilan incomplet — valeurs inconnues : {', '.join(result.get('missing', [])) or 'aucune donnée'}", codes
    if tool == "validate_diagram":
        return f"{result.get('diagram_type')} : {_short(result.get('reason', ''))}", codes
    if tool == "generate_pdf_report":
        if result.get("ok"):
            return f"PDF généré, {result.get('diagram_count')} vue(s)", codes
        return "REFUSÉ : " + _short(result.get("error", ""), 220), codes
    if tool == "request_clarification":
        return f"{result.get('recorded', 0)} question(s) transmise(s)", codes
    return "", codes


@dataclass(frozen=True)
class SessionReply:
    """Response returned to the web API after one user chat turn."""

    session_id: str
    reply_text: str
    waiting_for_user: bool
    pdf_filename: str | None = None
    pdf_url: str | None = None
    input1_version: str | None = None
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    sysml_code: str | None = None
    model_name: str | None = None


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


class AgentSession:
    """In-memory multi-agent session for SysML v2 modeling."""

    def __init__(self, output_dir: str, session_id: str | None = None, client: Any = None) -> None:
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.output_dir = output_dir
        os.makedirs(self.output_dir, exist_ok=True)
        self._client = client
        self.contents: list[dict[str, Any]] = []
        self.input1: Input1 | None = None
        self.sysml_code: str = ""
        self.doc_name: str | None = None
        self.last_physics: dict[str, Any] = {"status": "non calculé", "total_mass_kg": None, "total_power_w": None, "autonomy_min": None}
        self.last_check: dict[str, Any] | None = None
        self.last_review: dict[str, Any] | None = None
        self.last_satisfy_recall: float | None = None
        self.last_syntax_ok: bool = False
        self.last_pdf_path: str | None = None
        self.last_pdf_filename: str | None = None
        self._specification_review_complete = False
        self._source_specification = ""
        self._pending_gaps: tuple[dict[str, str], ...] = ()
        self._clarification_answers: list[str] = []
        self._review_ambiguities: list[str] = []
        self._approved_assumptions: list[str] = []
        self._confirmed_clarifications: list[str] = []
        self._agent_question_pending = False
        self._review_trace: dict[str, Any] | None = None
        self._trace_log: list[dict[str, Any]] = []
        self._modeler_runs = 0
        self.last_ungrounded_numeric_claims: list[dict[str, str]] = []

    # ------------------------------------------------------------------ helpers
    def _get_client(self) -> Any:
        if self._client is None:
            self._client = GeminiToolsClient()
        return self._client

    def _logged(self, agent: str, tool: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Record who called what, toward whom, and a one-line outcome (information-flow trace)."""
        target, is_verifier = _FLOW_TARGETS.get(tool, (tool, False))

        def wrapper(**kwargs: Any) -> Any:
            entry: dict[str, Any] = {
                "step": len(self._trace_log) + 1,
                "agent": agent,
                "tool": tool,
                "target": target,
                "verifier": is_verifier,
                "depth": 0 if agent == ORCHESTRATOR else 1,
            }
            self._trace_log.append(entry)
            result = fn(**kwargs)
            if isinstance(result, dict):
                ok = result.get("ok", result.get("all_ok"))
                if ok is not None:
                    entry["ok"] = bool(ok)
                for key in ("status", "verdict"):
                    if key in result:
                        entry[key] = result[key]
                entry["detail"], entry["codes"] = _summarize_result(tool, result)
            return result
        return wrapper

    def blocking_issues(self) -> list[str]:
        """Reasons why the current model cannot be finalized (empty list = acceptable)."""
        if not self.sysml_code.strip():
            return ["Aucun modèle SysML v2."]
        check = self.last_check
        if check is None or check.get("code_hash") != _code_hash(self.sysml_code):
            return ["Le modèle actuel n'a pas été vérifié par l'Agent 4 (check_sysml)."]
        issues: list[str] = []
        issues += [f"Syntaxe : {e}" for e in check["syntax_errors"]]
        issues += [f"{e['code']} {e['element']} : {e['message']}" for e in check["semantic"]["errors"]]
        issues += [
            f"Valeur non justifiée : {c['component']}.{c['attribute']} = {c['value']}"
            for c in check["ungrounded_numeric_claims"]
        ]
        return issues

    def exportable_sysml(self) -> tuple[str | None, str | None]:
        """Return only a syntax/semantic/grounding/review validated SysML model."""
        if self.blocking_issues():
            return None, None
        check = self.last_check
        if not check or check.get("all_ok") is not True:
            return None, None
        review = self.last_review
        if (
            review is None
            or review.get("code_hash") != _code_hash(self.sysml_code)
            or review.get("verdict") != "conforme"
        ):
            return None, None
        model_name = self.input1.project_name if self.input1 else None
        return self.sysml_code, model_name

    def record_review(self, review: dict[str, Any]) -> None:
        self.last_review = {**review, "code_hash": _code_hash(self.sysml_code)}

    def _next_version(self) -> tuple[str, str | None]:
        if self.input1 is None:
            return "1.0", None
        major, minor = self.input1.version.split(".")
        return f"{major}.{int(minor) + 1}", self.input1.version

    def _provenance_text(self) -> str:
        return "\n".join([
            self._source_specification,
            *self._confirmed_clarifications,
            *(self.input1.clarifications if self.input1 is not None else []),
        ])

    # -------------------------------------------------------------- agent tools
    def _tool_save_input1(
        self,
        project_name: str,
        description: str,
        requirements: list[dict[str, Any]],
        components: list[dict[str, Any]] | None = None,
        ambiguities: list[str] | None = None,
        assumptions: list[str] | None = None,
    ) -> dict[str, Any]:
        ignored = [item for item in (assumptions or []) if item not in self._approved_assumptions]
        version, prev = self._next_version()
        try:
            inp = Input1(
                version=version,
                previous_version=prev,
                project_name=project_name,
                description=description,
                requirements=[Requirement(**r) for r in requirements],
                components=[Component(**c) for c in (components or [])],
                ambiguities=list(dict.fromkeys([*(ambiguities or []), *self._review_ambiguities])),
                assumptions=list(dict.fromkeys(self._approved_assumptions)),
                clarifications=list(dict.fromkeys(self._confirmed_clarifications)),
            )
        except ValidationError as exc:
            return {"ok": False, "errors": json.loads(exc.json())}
        self.input1 = inp
        result: dict[str, Any] = {
            "ok": True,
            "version": inp.version,
            "previous_version": inp.previous_version,
            "requirements_count": len(inp.requirements),
            "assumptions_recorded": list(inp.assumptions),
        }
        if ignored:
            result["ignored_assumptions"] = ignored
            result["note"] = (
                "Hypothèses non approuvées par l'utilisateur ignorées : seules les hypothèses validées "
                "par la revue préalable sont enregistrées (automatiquement)."
            )
        return result

    def _tool_check_sysml(self, sysml_code: str) -> dict[str, Any]:
        syntax_ok, syntax_errors = check_sysml_syntax(sysml_code)
        syntax_errors = list(syntax_errors)
        bad_parts = [
            f"'{m.group(0).strip()}' — manque ':' (syntaxe: 'part {m.group(1)} : {m.group(2)};')"
            for m in re.finditer(r"\bpart\s+(?!def\b)(\w+)\s+(\w+)\s*[;{]", sysml_code)
        ]
        if bad_parts:
            syntax_errors.append(f"Déclarations sans ':' détectées: {bad_parts}")
            syntax_ok = False

        requirements = self.input1.requirements if self.input1 else []
        components = self.input1.components if self.input1 else []
        semantic = check_model_semantics(sysml_code, requirements, components)
        claims = find_ungrounded_numeric_claims(
            sysml_code,
            self._provenance_text(),
            components,
            self.input1.assumptions if self.input1 else [],
        )
        req_ids = [r.id for r in requirements]
        recall = round((len(req_ids) - len(semantic.missing_satisfy)) / len(req_ids) * 100.0, 1) if req_ids else None
        parsed = parse_sysml_code(sysml_code)

        self.sysml_code = sysml_code
        self.last_syntax_ok = syntax_ok
        self.last_satisfy_recall = recall
        self.last_ungrounded_numeric_claims = claims
        all_ok = syntax_ok and semantic.ok and not claims and self.input1 is not None
        self.last_check = {
            "code_hash": _code_hash(sysml_code),
            "all_ok": all_ok,
            "syntax_ok": syntax_ok,
            "syntax_errors": syntax_errors,
            "semantic": semantic.to_dict(),
            "grounding_ok": not claims,
            "ungrounded_numeric_claims": claims,
            "satisfy_recall_pct": recall,
            "missing_req_ids": semantic.missing_satisfy,
            "parsed_summary": {
                "part_defs_count": len(parsed.model.part_defs),
                "part_names": list(parsed.model.part_defs),
                "system_block": parsed.model.root().name if parsed.model.root() else None,
                "requirement_defs_count": len(parsed.model.requirements),
                "states_count": len(parsed.states),
                "transitions_count": len(parsed.transitions),
                "connections_count": len(parsed.connections),
            },
        }
        result = {k: v for k, v in self.last_check.items() if k != "code_hash"}
        if self.input1 is None:
            result["note"] = "Input1 absent : la traçabilité ne peut pas être vérifiée."
        return result

    def _tool_compute_physics(self, components: list[dict[str, Any]], battery_wh: float | None = None) -> dict[str, Any]:
        missing = [
            f"{c.get('name', '?')}.{attr}"
            for c in components
            for attr in ("mass_kg", "power_w")
            if c.get(attr) is None
        ]
        complete = not missing and bool(components)
        total_mass = round(sum(float(c["mass_kg"]) for c in components), 3) if complete else None
        total_power = round(sum(float(c["power_w"]) for c in components), 2) if complete else None
        autonomy_min = (
            round(float(battery_wh) / total_power * 60.0, 1)
            if complete and battery_wh is not None and total_power and total_power > 0
            else None
        )
        self.last_physics = {
            "status": "complet" if complete else "incomplet",
            "missing": missing,
            "total_mass_kg": total_mass,
            "total_power_w": total_power,
            "autonomy_min": autonomy_min,
            "components": list(components),
        }
        return {k: v for k, v in self.last_physics.items() if k != "components"}

    def _diagram_readiness(self, diagram_type: str) -> tuple[bool, str]:
        parsed = parse_sysml_code(self.sysml_code)
        model = parsed.model
        sem_errors = (self.last_check or {}).get("semantic", {}).get("errors", [])

        def errors_with(prefixes: tuple[str, ...]) -> list[str]:
            return [f"{e['code']} {e['element']}" for e in sem_errors if e["code"].startswith(prefixes)]

        if diagram_type == "general":
            if not any(el.name and not re.fullmatch(r"(?i)req[-_ ]?\d+", el.name) for el, _ in walk(model.tree)
                       if el.kind not in ("root", "package", "feature")):
                return False, "Aucune définition ni usage à montrer hors exigences."
            return True, "Vue générale disponible (définitions, usages et relations du modèle)."
        if diagram_type == "context_bdd":
            linked = any(p.specializes for p in model.part_defs.values())
            if model.root() is None and len(model.part_defs) != 1 and not linked:
                return False, "Aucun bloc système ne compose les sous-systèmes : la hiérarchie BDD est vide."
            return True, "Hiérarchie des définitions disponible."
        if diagram_type == "seq":
            if not sequence_graphs(model.tree):
                return False, "Il faut des messages (`message m of T from a.e to b.e;`) entre parties."
            return True, "Séquence de messages disponible."
        if diagram_type in ("req", "uc"):
            if not model.requirements:
                return False, "Aucune requirement def dans le modèle."
            return True, f"{len(model.requirements)} exigences modélisées."
        if diagram_type == "ibd":
            root = model.root()
            if root is None or len(root.parts) < 2 or not root.connections:
                return False, "Il faut un bloc système avec au moins 2 parts reliées par des connect."
            bad = errors_with(("IBD-", "CONN-"))
            return (not bad, "Connexions cohérentes." if not bad else f"Connexions à corriger : {bad}")
        if diagram_type == "stm":
            machines = [sm for sm in model.state_machines if len(sm.states) >= 2]
            if not machines or not any(sm.transitions for sm in machines):
                return False, "Il faut un state def avec au moins 2 états et leurs transitions."
            bad = errors_with(("STM-",))
            return (not bad, "Machine à états complète." if not bad else f"États / transitions à corriger : {bad}")
        if diagram_type == "act":
            if not any((len(af.actions) >= 2 and af.successions) or any(a.startswith("loop#") for a in af.actions)
                       for af in model.action_flows):
                return False, "Il faut un enchaînement d'au moins 2 actions (first/then, succession, flow) ou une boucle."
            bad = errors_with(("ACT-",))
            return (not bad, "Enchaînement d'actions disponible." if not bad else f"Actions à corriger : {bad}")
        if diagram_type == "par":
            if self.last_physics.get("status") != "complet":
                return False, "Bilan physique absent ou incomplet (compute_physics)."
            return True, "Bilan physique complet."
        return False, f"Type inconnu : '{diagram_type}'. Types valides : {', '.join(VALID_DIAGRAM_TYPES)}."

    def _tool_validate_diagram(self, diagram_type: str) -> dict[str, Any]:
        ok, reason = self._diagram_readiness(diagram_type)
        return {"ok": ok, "diagram_type": diagram_type, "reason": reason}

    def _tool_generate_pdf_report(self, methodology: str, diagrams: list[dict[str, Any]]) -> dict[str, Any]:
        if not (1 <= len(diagrams) <= 4):
            return {"ok": False, "error": f"Le rapport doit contenir entre 1 et 4 diagrammes (reçu: {len(diagrams)})."}
        if self.input1 is None:
            return {"ok": False, "error": "Appelez d'abord run_elicitation (Input1 absent)."}
        blocking = self.blocking_issues()
        if blocking:
            return {"ok": False, "error": "Modèle non finalisable : " + " | ".join(blocking[:8])}
        review = self.last_review
        if review is None or review.get("code_hash") != _code_hash(self.sysml_code):
            return {"ok": False, "error": "Le modèle actuel n'a pas été relu par l'Agent 6 (run_reviewer)."}
        if review.get("verdict") != "conforme":
            issues = "; ".join(f"{i['element']} : {i['problem']}" for i in review.get("issues", [])[:5])
            return {"ok": False, "error": f"Revue Agent 6 non conforme : {issues or review.get('error', '')}"}

        specs: list[DiagramSpec] = []
        for d in diagrams:
            dtype = str(d.get("type", ""))
            if dtype not in VALID_DIAGRAM_TYPES:
                return {"ok": False, "error": f"Type de diagramme invalide: {dtype}"}
            ok, reason = self._diagram_readiness(dtype)
            if not ok:
                return {"ok": False, "error": f"Vue '{dtype}' impossible : {reason}"}
            specs.append(DiagramSpec(
                type=dtype,
                title=str(d.get("title", dtype)),
                comment=str(d.get("comment", "")),
                layout_direction="DOWN" if d.get("layout_direction") == "DOWN" else "RIGHT",
            ))

        plan = DiagramPlan(methodology=methodology or "MagicGrid", diagrams=specs)
        parsed = parse_sysml_code(self.sysml_code)
        phys_by_name = {str(pc.get("name", "")).strip().lower(): pc for pc in self.last_physics.get("components", [])}
        comps = []
        for c in self.input1.components:
            pc = phys_by_name.get(c.name.strip().lower(), {})
            comps.append({"name": c.name, "description": c.description, "mass_kg": pc.get("mass_kg"), "power_w": pc.get("power_w"), "ports": []})

        l2 = Livrable2Result(
            project_name=self.input1.project_name,
            conops=self.input1.description,
            requirements=[{"id": r.id, "text": r.text} for r in self.input1.requirements],
            components=comps,
            ebom=[],
            sysml_code=self.sysml_code,
            syntax_ok=self.last_syntax_ok,
            syntax_errors=[],
            total_mass_kg=self.last_physics.get("total_mass_kg"),
            total_power_w=self.last_physics.get("total_power_w"),
            autonomy_min=self.last_physics.get("autonomy_min"),
            soft_warnings=[],
            ambiguities=[],
            satisfy_recall_pct=self.last_satisfy_recall or 0.0,
            passed=True,
        )
        rendered = render_selected_diagrams(l2, plan, self.output_dir, raw_prompt=self.input1.description)

        from report_generator import generate_dynamic_pdf_report

        slug = re.sub(r"[^a-z0-9]+", "_", self.input1.project_name.lower()).strip("_") or "systeme"
        pdf_filename = f"rapport_{slug}_v{self.input1.version.replace('.', '_')}_{self.session_id[:6]}.pdf"
        pdf_path = os.path.join(self.output_dir, pdf_filename)
        alerts = [{"title": "Point d'arbitrage", "text": str(a)} for a in self.input1.ambiguities]
        alerts += [{"title": "Hypothèse retenue", "text": str(a)} for a in self.input1.assumptions]
        alerts += [{"title": "Clarification utilisateur", "text": str(a)} for a in self.input1.clarifications]
        alerts += [
            {"title": f"Remarque Agent 6 ({i['element']})", "text": f"{i['problem']} — {i['fix']}"}
            for i in review.get("issues", [])
        ]
        alerts += [
            {"title": f"Avertissement Agent 4 ({w['code']})", "text": w["message"]}
            for w in (self.last_check or {}).get("semantic", {}).get("warnings", [])
        ]
        canonical = {
            "title": f"{self.input1.project_name} (v{self.input1.version})",
            "conops": self.input1.description,
            "sysml_code": self.sysml_code,
            "diagrams": rendered,
            "ebom": [],
            "metier": {"alerts": alerts},
            "v2_pipeline": {"physics": self.last_physics, "satisfy_recall_pct": self.last_satisfy_recall},
        }
        generate_dynamic_pdf_report(canonical, pdf_path, doc_name=self.doc_name)
        self.last_pdf_path = pdf_path
        self.last_pdf_filename = pdf_filename
        return {
            "ok": True,
            "pdf_filename": pdf_filename,
            "diagram_count": len(rendered),
            "methodology": plan.methodology,
            "rendered_stats": {
                "part_defs_in_code": len(parsed.model.part_defs),
                "requirements_in_code": len(parsed.model.requirements),
                "states_in_code": len(parsed.states),
                "transitions_in_code": len(parsed.transitions),
                "physics": {k: v for k, v in self.last_physics.items() if k != "components"},
                "diagrams_rendered": [
                    {"type": d["type"], "title": d["title"], "rendered": bool(d["img_path"]), "error": d.get("render_error", "")}
                    for d in rendered
                ],
            },
        }

    MAX_MODELER_RUNS_PER_MESSAGE = 3

    def _run_modeler_limited(self, instructions: str = "") -> dict[str, Any]:
        """Lucid stop enforced by code: the orchestrator cannot loop on the modeler indefinitely."""
        self._modeler_runs += 1
        if self._modeler_runs > self.MAX_MODELER_RUNS_PER_MESSAGE:
            return {
                "ok": False,
                "error": (
                    f"Limite de {self.MAX_MODELER_RUNS_PER_MESSAGE} cycles de modélisation atteinte pour ce message. "
                    "Arrête-toi et explique à l'utilisateur précisément ce qui bloque."
                ),
                "remaining_errors": self.blocking_issues(),
            }
        return run_modeler(self, instructions)

    # ------------------------------------------------------------- main entry
    def handle_message(
        self,
        user_text: str,
        *,
        attached_text: str = "",
        doc_name: str = "",
        max_steps: int = 14,
    ) -> SessionReply:
        """Process one user message: gap review (Agent 2 gate), then the Agent 7 loop."""
        if doc_name:
            self.doc_name = doc_name
        self._trace_log = []
        self._modeler_runs = 0

        parts_text = user_text.strip()
        if attached_text.strip():
            label = doc_name or "document_joint.pdf"
            parts_text = f"{parts_text}\n\n[Contenu extrait de {label}]:\n{attached_text.strip()}"

        if self._agent_question_pending:
            self._confirmed_clarifications.append(parts_text)
            self._agent_question_pending = False

        self.contents.append({"role": "user", "parts": [{"text": parts_text}]})
        prev_pdf = self.last_pdf_filename

        if self.input1 is None and not self._specification_review_complete:
            if not self._source_specification:
                self._source_specification = parts_text
            elif self._pending_gaps:
                self._clarification_answers.append(parts_text)

            review = review_specification(
                self._get_client(),
                self._source_specification,
                pending_gaps=self._pending_gaps,
                clarification_answers=tuple(self._clarification_answers),
            )
            self._pending_gaps = review.blocking_gaps
            self._review_ambiguities = list(dict.fromkeys([*self._review_ambiguities, *review.non_blocking_gaps]))
            self._approved_assumptions = list(dict.fromkeys([*self._approved_assumptions, *review.approved_assumptions]))
            if self._pending_gaps:
                lines = ["Avant de poursuivre, j’ai besoin de clarifier les points qui affectent le modèle demandé :"]
                for index, gap in enumerate(self._pending_gaps, start=1):
                    lines.append(f"{index}. {gap['topic']} — {gap['reason']}\n   {gap['question']}")
                lines.append(
                    "Si vous ne connaissez pas une valeur, dites-le. Vous pouvez aussi demander une proposition; "
                    "elle restera une hypothèse tant que vous ne l'aurez pas explicitement approuvée."
                )
                question = "\n".join(lines)
                self.contents.append({"role": "model", "parts": [{"text": question}]})
                self._review_trace = {"step": 0, "agent": "Agent 2 (revue des lacunes)", "tool": "specification_gap_review",
                                      "target": "Utilisateur", "verifier": True, "depth": 0,
                                      "status": "waiting_for_user", "gaps": list(self._pending_gaps),
                                      "detail": f"{len(self._pending_gaps)} information(s) bloquante(s) à demander",
                                      "codes": [g["topic"] for g in self._pending_gaps]}
                return SessionReply(self.session_id, question, True, input1_version=None, tool_trace=[self._review_trace])
            if self._clarification_answers:
                self._confirmed_clarifications = list(dict.fromkeys([*self._confirmed_clarifications, *self._clarification_answers]))
            self._review_trace = {"step": 0, "agent": "Agent 2 (revue des lacunes)", "tool": "specification_gap_review",
                                  "target": "Agent 7 (orchestrateur)", "verifier": True, "depth": 0,
                                  "status": "complete", "non_blocking_gaps": len(self._review_ambiguities),
                                  "approved_assumptions": len(self._approved_assumptions),
                                  "detail": f"aucune lacune bloquante · {len(self._review_ambiguities)} point(s) non bloquant(s) · "
                                            f"{len(self._approved_assumptions)} hypothèse(s) approuvée(s)",
                                  "codes": []}
            self._specification_review_complete = True

        log = self._logged
        handlers = {
            "run_elicitation": log(ORCHESTRATOR, "run_elicitation", lambda instructions="": run_elicitation(self, instructions)),
            "run_modeler": log(ORCHESTRATOR, "run_modeler", self._run_modeler_limited),
            "run_reviewer": log(ORCHESTRATOR, "run_reviewer", lambda: run_reviewer(self)),
            "compute_physics": log(ORCHESTRATOR, "compute_physics", self._tool_compute_physics),
            "validate_diagram": log(ORCHESTRATOR, "validate_diagram", self._tool_validate_diagram),
            "generate_pdf_report": log(ORCHESTRATOR, "generate_pdf_report", self._tool_generate_pdf_report),
        }
        loop_res: AgentLoopResult = run_agent_loop(
            client=self._get_client(),
            system_prompt=SYSTEM_PROMPT + "\n\nArbitrages de la revue préalable :\n" + json.dumps(
                {"non_blocking_gaps": self._review_ambiguities, "approved_assumptions": self._approved_assumptions},
                ensure_ascii=False,
            ),
            contents=self.contents,
            tools=TOOL_DECLARATIONS,
            tool_handlers=handlers,
            max_steps=max_steps,
        )
        self.contents = loop_res.contents
        self._agent_question_pending = loop_res.waiting_for_user
        if loop_res.waiting_for_user:
            self._trace_log.append({
                "step": len(self._trace_log) + 1, "agent": ORCHESTRATOR, "tool": "ask_user",
                "target": "Utilisateur", "verifier": False, "depth": 0, "status": "waiting_for_user",
                "detail": _short(loop_res.final_text), "codes": [],
            })

        new_pdf = self.last_pdf_filename if self.last_pdf_filename != prev_pdf else None
        sysml_code, model_name = self.exportable_sysml()
        return SessionReply(
            session_id=self.session_id,
            reply_text=loop_res.final_text,
            waiting_for_user=loop_res.waiting_for_user,
            pdf_filename=new_pdf,
            pdf_url=f"/api/chat/pdf/{new_pdf}" if new_pdf else None,
            input1_version=self.input1.version if self.input1 else None,
            tool_trace=([self._review_trace] if self._review_trace else []) + self._trace_log,
            sysml_code=sysml_code,
            model_name=model_name,
        )

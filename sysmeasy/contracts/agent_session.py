"""Stateful agentic chat session connecting Gemini tool-calling to real SysML/PDF tools."""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from sysmeasy.contracts.agent_loop import AgentLoopResult, run_agent_loop
from sysmeasy.contracts.gemini_tools_client import GeminiToolsClient
from sysmeasy.contracts.input1_v3 import Component, Input1, Requirement
from sysmeasy.livrable2_pipeline import Livrable2Result
from sysmeasy.methodology.diagram_renderer import parse_sysml_code, render_selected_diagrams
from sysmeasy.methodology.diagram_selector import DiagramPlan, DiagramSpec, VALID_DIAGRAM_TYPES
from sysmeasy.validation.antlr_compiler import check_sysml_syntax

SYSTEM_PROMPT = """Tu es SysmEasy, un assistant d'ingénierie système (MBSE / SysML v2).
Tu pilotes la modélisation à l'aide de tes outils, sans jamais rien inventer ni coder en dur :

1. **Analyser le besoin** (texte ou cahier des charges PDF joint).
2. **Clarifier si nécessaire** : si des informations critiques manquent ou sont ambiguës (ex: tension, autonomie, masse max, modes de fonctionnement), appelle `ask_user` pour poser tes questions directement dans le chat et attends la réponse de l'utilisateur.
3. **Structurer `Input1`** : appelle `save_input1` avec `project_name`, `description` (texte libre), `requirements` (`id`: `REQ-01`, `REQ-02`..., `text`), et `components` (`name`, `description`). Lors d'une modification demandée par l'utilisateur, mets à jour `Input1` en appelant de nouveau `save_input1` (la version s'incrémente automatiquement).
4. **Générer et vérifier le SysML v2** : écris un modèle SysML v2 propre et conforme à cette syntaxe exacte (car le générateur de diagrammes lit directement ce code) :
   - `package 'NomProjet' { private import ScalarValues::*; ... }`
   - `port def PowerPort;` / `port def SignalPort;`
   - `part def NomBloc { attribute mass_kg : Real = 120.0; attribute power_w : Real = 850.0; out port p_out : PowerPort; }` (`:` obligatoire, `mass_kg` et `power_w` doivent correspondre aux valeurs de `compute_physics`)
   - `part def SystemContext { part bloc1 : NomBloc; part bloc2 : AutreBloc; connect bloc1.p_out to bloc2.p_in; }` (avec `:` obligatoire, PAS de `part bloc1 NomBloc;`)
   - `requirement def 'REQ-01' { doc /* texte */ }` et `satisfy 'REQ-01' by SystemContext;`
   - Si des modes/états existent, déclare OBLIGATOIREMENT un bloc `state def Modes { state Veille; state Marche; transition t1 first Veille accept start_cmd then Marche; }`
   Appelle `check_sysml` et vérifie les compteurs `parsed_summary` renvoyés (`part_defs_count`, `requirement_defs_count`, `states_count`, `connections_count`). S'il y a des erreurs ou des compteurs à 0, corrige et rappelle `check_sysml`.
5. **Calculs physiques (si grandeurs chiffrées)** : appelle `compute_physics` avec les mêmes `mass_kg` et `power_w` que dans le SysML v2.
6. **Validation par diagramme avant PDF (OBLIGATOIRE)** : avant d'appeler `generate_pdf_report`, appelle `validate_diagram` pour CHAQUE type de diagramme prévu dans ta liste. Si `validate_diagram` renvoie `ok=false`, corrige le code SysML via `check_sysml`, puis re-valide ce diagramme avant de passer au suivant. Ne génère le PDF que lorsque TOUS les diagrammes sont validés.
7. **Générer le rapport PDF** : appelle `generate_pdf_report` en choisissant **3 à 4 diagrammes** cohérents avec `parsed_summary` selon la méthodologie PBSE/MBSE :
   - **Cas A (électromécanique / énergie / multi-composants)** : 3 vues minimum (`context_bdd` + `ibd` + `par` ou `act`) — 4 vues si `stm` **et** `par` sont tous deux critiques.
   - **Cas B (modes / états / boucle d'asservissement)** : 3 vues (`context_bdd`, `ibd`, `stm`) — `stm` exige `states_count >= 2` dans `parsed_summary`.
   - **Cas C (connectivité / interfaces / contraintes produit)** : 3 vues (`uc` ou `context_bdd`, `ibd`, `act`).
   - **Cas D (demande très simple sans comportement ni grandeurs physiques)** : 2 vues minimum (`context_bdd` + `ibd`). Réservé uniquement si le système n'a qu'1 composant et aucun mode.
   - `context_bdd` est TOUJOURS présent. `ibd` est TOUJOURS présent si `part_defs_count >= 2`. Ne mets jamais de diagramme redondant et ne dépasse jamais 4 diagrammes.
   Après avoir reçu le résultat de `generate_pdf_report`, lis `rendered_stats` et cite UNIQUEMENT ces valeurs dans ta réponse chat. Ne cite jamais de valeurs de `compute_physics` qui ne sont pas dans `rendered_stats`.

Réponds en français clair et concis."""

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "ask_user",
        "description": "Pose une question de clarification à l'utilisateur dans le chat et met la boucle en pause en attendant sa réponse.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "question": {"type": "STRING", "description": "Question claire et ciblée pour l'utilisateur."},
            },
            "required": ["question"],
        },
    },
    {
        "name": "save_input1",
        "description": "Enregistre ou met à jour le contrat Input1 validé par Pydantic (incrémente la version v1.0 -> v1.1 automatiquement).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "project_name": {"type": "STRING"},
                "description": {"type": "STRING"},
                "requirements": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "id": {"type": "STRING", "description": "Format REQ-01, REQ-02..."},
                            "text": {"type": "STRING"},
                        },
                        "required": ["id", "text"],
                    },
                },
                "components": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "name": {"type": "STRING"},
                            "description": {"type": "STRING"},
                        },
                        "required": ["name"],
                    },
                },
            },
            "required": ["project_name", "description", "requirements"],
        },
    },
    {
        "name": "check_sysml",
        "description": "Vérifie la syntaxe SysML v2 et la couverture des exigences REQ-XX par des clauses satisfy.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "sysml_code": {"type": "STRING", "description": "Code source SysML v2 complet."},
            },
            "required": ["sysml_code"],
        },
    },
    {
        "name": "compute_physics",
        "description": "Calcule de manière déterministe la masse totale, la puissance totale et l'autonomie (si battery_wh fourni).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "components": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "name": {"type": "STRING"},
                            "mass_kg": {"type": "NUMBER"},
                            "power_w": {"type": "NUMBER"},
                        },
                        "required": ["name"],
                    },
                },
                "battery_wh": {"type": "NUMBER", "description": "Énergie utile batterie en Wh (optionnel)."},
            },
            "required": ["components"],
        },
    },
    {
        "name": "validate_diagram",
        "description": "Vérifie qu'un type de diagramme peut être rendu depuis le sysml_code actuel et les calculs physiques. Appelez cet outil pour CHAQUE diagramme prévu AVANT d'appeler generate_pdf_report.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "diagram_type": {
                    "type": "STRING",
                    "description": "Type de diagramme à valider: context_bdd, uc, ibd, stm, act ou par.",
                },
            },
            "required": ["diagram_type"],
        },
    },
    {
        "name": "generate_pdf_report",
        "description": "Génère le rapport PDF avec 3 à 4 diagrammes rendus à l'intérieur selon les règles MBSE/PBSE. Appelez validate_diagram pour chaque diagramme prévu AVANT d'appeler cet outil.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "methodology": {"type": "STRING", "description": "MagicGrid, HarmonySE ou ARCADIA."},
                "diagrams": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "type": {"type": "STRING", "description": "context_bdd, uc, ibd, stm, act ou par."},
                            "title": {"type": "STRING"},
                            "comment": {"type": "STRING"},
                            "layout_direction": {"type": "STRING", "description": "RIGHT ou DOWN."},
                            "states": {"type": "ARRAY", "items": {"type": "STRING"}},
                            "transitions": {"type": "ARRAY", "items": {"type": "STRING"}},
                        },
                        "required": ["type", "title", "comment"],
                    },
                },
            },
            "required": ["methodology", "diagrams"],
        },
    },
]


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


class AgentSession:
    """In-memory conversational session for true agentic SysML v2 modeling."""

    def __init__(self, output_dir: str, session_id: str | None = None, client: Any = None) -> None:
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.output_dir = output_dir
        os.makedirs(self.output_dir, exist_ok=True)
        self._client = client
        self.contents: list[dict[str, Any]] = []
        self.input1: Input1 | None = None
        self.sysml_code: str = ""
        self.doc_name: str | None = None
        self.last_physics: dict[str, Any] = {"total_mass_kg": 0.0, "total_power_w": 0.0, "autonomy_min": None}
        self.last_satisfy_recall: float = 0.0
        self.last_syntax_ok: bool = False
        self.last_pdf_path: str | None = None
        self.last_pdf_filename: str | None = None

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = GeminiToolsClient()
        return self._client

    def _next_version(self) -> tuple[str, str | None]:
        if self.input1 is None:
            return "1.0", None
        major, minor = self.input1.version.split(".")
        return f"{major}.{int(minor) + 1}", self.input1.version

    def _tool_save_input1(
        self,
        project_name: str,
        description: str,
        requirements: list[dict[str, Any]],
        components: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        version, prev = self._next_version()
        try:
            inp = Input1(
                version=version,
                previous_version=prev,
                project_name=project_name,
                description=description,
                requirements=[Requirement(**r) for r in requirements],
                components=[Component(**c) for c in (components or [])],
            )
        except ValidationError as exc:
            return {"ok": False, "errors": exc.errors()}
        self.input1 = inp
        return {"ok": True, "version": inp.version, "previous_version": inp.previous_version, "requirements_count": len(inp.requirements)}

    def _tool_validate_diagram(self, diagram_type: str) -> dict[str, Any]:
        """Pre-flight check: can this diagram type be rendered from current sysml_code?"""
        parsed = parse_sysml_code(self.sysml_code)
        checks: dict[str, tuple[bool, str]] = {
            "context_bdd": (True, "Prêt à rendre"),
            "uc": (True, "Prêt à rendre"),
            "act": (True, "Prêt à rendre"),
            "ibd": (
                len(parsed.parts) >= 2,
                f"Besoin >= 2 part def dans sysml_code, trouvé {len(parsed.parts)}: {[p['name'] for p in parsed.parts]}. Ajoutez des blocs 'part def' et rappellez check_sysml.",
            ),
            "stm": (
                len(parsed.states) >= 2,
                f"Besoin >= 2 états dans un bloc 'state def', trouvé {len(parsed.states)}: {list(parsed.states)}. Ajoutez 'state def Modes {{ state Veille; state Marche; ... }}' et rappellez check_sysml.",
            ),
            "par": (
                len(parsed.parts) >= 1 and self.last_physics.get("total_mass_kg", 0.0) > 0,
                "Besoin d'au moins 1 part def dans sysml_code ET compute_physics doit avoir été appelé avec des grandeurs > 0.",
            ),
        }
        if diagram_type not in checks:
            return {"ok": False, "diagram_type": diagram_type, "reason": f"Type inconnu: '{diagram_type}'. Types valides: context_bdd, uc, ibd, stm, act, par."}
        ok, reason = checks[diagram_type]
        return {"ok": ok, "diagram_type": diagram_type, "reason": reason}

    def _tool_check_sysml(self, sysml_code: str) -> dict[str, Any]:
        syntax_ok, syntax_errors = check_sysml_syntax(sysml_code)
        parsed = parse_sysml_code(sysml_code)
        missing: list[str] = []
        recall = 100.0
        if self.input1 is not None:
            satisfied = set(re.findall(r"satisfy\s+(?:requirement\s+)?(REQ-\d+)", sysml_code, flags=re.IGNORECASE))
            req_ids = [r.id for r in self.input1.requirements]
            missing = [rid for rid in req_ids if rid not in satisfied]
            recall = round(((len(req_ids) - len(missing)) / len(req_ids)) * 100.0, 1) if req_ids else 100.0

        # Guard B: detect "part X Y;" declarations missing the ":" colon
        raw_part_re = re.compile(r"\bpart\s+(?!def\b)(\w+)\s+(\w+)\s*[;{]")
        bad_parts = []
        for m in raw_part_re.finditer(sysml_code):
            snippet = m.group(0)
            bad_parts.append(
                f"'{snippet.strip()}' — manque ':' "
                f"(syntaxe: 'part {m.group(1)} : {m.group(2)};')"
            )
        if bad_parts:
            syntax_errors = list(syntax_errors) + [f"Déclarations sans ':' détectées: {bad_parts}"]
            syntax_ok = False

        self.sysml_code = sysml_code
        self.last_syntax_ok = syntax_ok
        self.last_satisfy_recall = recall
        return {
            "syntax_ok": syntax_ok,
            "syntax_errors": syntax_errors,
            "satisfy_recall_pct": recall,
            "missing_req_ids": missing,
            "parsed_summary": {
                "part_defs_count": len(parsed.parts),
                "part_names": [p["name"] for p in parsed.parts],
                "requirement_defs_count": len(parsed.requirements),
                "states_count": len(parsed.states),
                "transitions_count": len(parsed.transitions),
                "connections_count": len(parsed.connections),
            },
        }

    def _tool_compute_physics(self, components: list[dict[str, Any]], battery_wh: float | None = None) -> dict[str, Any]:
        total_mass = round(sum(float(c.get("mass_kg") or 0.0) for c in components), 3)
        total_power = round(sum(float(c.get("power_w") or 0.0) for c in components), 2)
        autonomy_min = round((float(battery_wh) / total_power) * 60.0, 1) if (battery_wh and total_power > 0) else None
        self.last_physics = {
            "total_mass_kg": total_mass,
            "total_power_w": total_power,
            "autonomy_min": autonomy_min,
            "components": list(components),
        }
        return {
            "total_mass_kg": total_mass,
            "total_power_w": total_power,
            "autonomy_min": autonomy_min,
        }

    def _tool_generate_pdf_report(self, methodology: str, diagrams: list[dict[str, Any]]) -> dict[str, Any]:
        if self.input1 is None:
            return {"ok": False, "error": "Appelez d'abord save_input1 avant de générer le PDF."}
        if not self.sysml_code.strip():
            return {"ok": False, "error": "Appelez d'abord check_sysml avec un modèle SysML v2 valide."}
        if not (2 <= len(diagrams) <= 4):
            return {"ok": False, "error": f"Le rapport doit contenir entre 2 et 4 diagrammes (reçu: {len(diagrams)})."}

        parsed = parse_sysml_code(self.sysml_code)

        # Guard A: physics-SysML consistency — SysML mass attributes must match compute_physics
        declared_mass = float(self.last_physics.get("total_mass_kg") or 0.0)
        if declared_mass > 0.0:
            parsed_mass = sum(
                float(p.get("mass_kg", 0.0)) for p in parsed.parts
            )
            if parsed_mass < 1.0 and abs(parsed_mass - declared_mass) > 1.0:
                return {
                    "ok": False,
                    "error": (
                        f"Incohérence physique: compute_physics donne {declared_mass} kg "
                        f"mais sysml_code parsé donne {parsed_mass:.1f} kg (attributs 'mass_kg' manquants ou mal nommés). "
                        f"Ajoutez 'attribute mass_kg : Real = X.X;' dans chaque part def et rappellez check_sysml."
                    ),
                }
        specs: list[DiagramSpec] = []
        for d in diagrams:
            dtype = str(d.get("type", "ibd"))
            if dtype not in VALID_DIAGRAM_TYPES:
                return {"ok": False, "error": f"Type de diagramme invalide: {dtype}"}
            if dtype == "stm" and len(parsed.states) < 2:
                return {
                    "ok": False,
                    "error": "Diagramme 'stm' demandé, mais sysml_code ne contient pas de bloc 'state def' avec >= 2 états. Ajoutez-le via check_sysml avant de générer le PDF.",
                }
            if dtype == "ibd" and len(parsed.parts) < 2:
                return {
                    "ok": False,
                    "error": "Diagramme 'ibd' demandé, mais sysml_code contient moins de 2 'part def'. Complétez via check_sysml.",
                }
            specs.append(
                DiagramSpec(
                    type=dtype,
                    title=str(d.get("title", dtype)),
                    comment=str(d.get("comment", "")),
                    layout_direction="DOWN" if d.get("layout_direction") == "DOWN" else "RIGHT",
                    states=[str(s) for s in (d.get("states") or [])],
                    transitions=[str(t) for t in (d.get("transitions") or [])],
                )
            )

        plan = DiagramPlan(methodology=methodology or "MagicGrid", diagrams=specs)
        reqs = [{"id": r.id, "text": r.text} for r in self.input1.requirements]
        phys_by_name = {
            str(pc.get("name", "")).strip().lower(): pc
            for pc in self.last_physics.get("components", [])
        }
        comps = []
        for c in self.input1.components:
            pc = phys_by_name.get(c.name.strip().lower(), {})
            comps.append({
                "name": c.name,
                "description": c.description,
                "mass_kg": float(pc.get("mass_kg") or 0.0),
                "power_w": float(pc.get("power_w") or 0.0),
                "ports": [],
            })

        l2 = Livrable2Result(
            project_name=self.input1.project_name,
            conops=self.input1.description,
            requirements=reqs,
            components=comps,
            ebom=[],
            sysml_code=self.sysml_code,
            syntax_ok=self.last_syntax_ok,
            syntax_errors=[],
            total_mass_kg=float(self.last_physics.get("total_mass_kg") or 0.0),
            total_power_w=float(self.last_physics.get("total_power_w") or 0.0),
            autonomy_min=self.last_physics.get("autonomy_min"),
            soft_warnings=[],
            ambiguities=[],
            satisfy_recall_pct=self.last_satisfy_recall,
            passed=self.last_syntax_ok,
        )

        rendered = render_selected_diagrams(l2, plan, self.output_dir, raw_prompt=self.input1.description)

        from report_generator import generate_dynamic_pdf_report

        slug = re.sub(r"[^a-z0-9]+", "_", self.input1.project_name.lower()).strip("_") or "systeme"
        pdf_filename = f"rapport_{slug}_v{self.input1.version.replace('.', '_')}_{self.session_id[:6]}.pdf"
        pdf_path = os.path.join(self.output_dir, pdf_filename)
        alerts = []
        for amb in (self.input1.ambiguities or []):
            alerts.append({"title": "Point d'arbitrage", "text": str(amb)})
        for warn in (self.input1.assumptions or []):
            alerts.append({"title": "Hypothèse retenue", "text": str(warn)})

        canonical = {
            "title": f"{self.input1.project_name} (v{self.input1.version})",
            "conops": self.input1.description,
            "sysml_code": self.sysml_code,
            "diagrams": rendered,
            "ebom": [],
            "metier": {"alerts": alerts},
            "v2_pipeline": {
                "physics": self.last_physics,
                "satisfy_recall_pct": self.last_satisfy_recall,
            },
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
                "part_defs_in_code": len(parsed.parts),
                "part_names": [p["name"] for p in parsed.parts],
                "states_in_code": len(parsed.states),
                "total_mass_kg": float(self.last_physics.get("total_mass_kg") or 0.0),
                "total_power_w": float(self.last_physics.get("total_power_w") or 0.0),
                "diagrams_rendered": [
                    {"type": d.get("type", ""), "title": d.get("title", "")} for d in rendered
                ],
            },
        }

    def handle_message(
        self,
        user_text: str,
        *,
        attached_text: str = "",
        doc_name: str = "",
        max_steps: int = 12,
    ) -> SessionReply:
        """Process one user message through the real Gemini agent loop."""
        if doc_name:
            self.doc_name = doc_name

        parts_text = user_text.strip()
        if attached_text.strip():
            label = doc_name or "document_joint.pdf"
            parts_text = f"{parts_text}\n\n[Contenu extrait de {label}]:\n{attached_text.strip()}"

        self.contents.append({"role": "user", "parts": [{"text": parts_text}]})
        prev_pdf = self.last_pdf_filename

        handlers = {
            "save_input1": self._tool_save_input1,
            "check_sysml": self._tool_check_sysml,
            "compute_physics": self._tool_compute_physics,
            "validate_diagram": self._tool_validate_diagram,
            "generate_pdf_report": self._tool_generate_pdf_report,
        }
        loop_res: AgentLoopResult = run_agent_loop(
            client=self._get_client(),
            system_prompt=SYSTEM_PROMPT,
            contents=self.contents,
            tools=TOOL_DECLARATIONS,
            tool_handlers=handlers,
            max_steps=max_steps,
        )
        self.contents = loop_res.contents

        new_pdf = self.last_pdf_filename if self.last_pdf_filename != prev_pdf else None
        pdf_url = f"/api/chat/pdf/{new_pdf}" if new_pdf else None
        return SessionReply(
            session_id=self.session_id,
            reply_text=loop_res.final_text,
            waiting_for_user=loop_res.waiting_for_user,
            pdf_filename=new_pdf,
            pdf_url=pdf_url,
            input1_version=self.input1.version if self.input1 else None,
            tool_trace=loop_res.tool_trace,
        )

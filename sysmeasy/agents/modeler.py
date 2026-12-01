"""Agent 3 (modélisation) : writes and repairs the SysML v2 model until Agent 4 accepts it."""

from __future__ import annotations

import json
from typing import Any

from sysmeasy.contracts.agent_loop import run_agent_loop
from sysmeasy.verification.sysml_model import sysml_identifier

AGENT_NAME = "Agent 3 (modélisation)"

PROMPT = """Tu es l'Agent 3 de SysmEasy : tu écris le modèle SysML v2 textuel à partir d'Input1.
Après chaque version complète du modèle, appelle `check_sysml` (Agent 4 : grammaire ANTLR, règles structurelles, traçabilité, provenance des nombres) et corrige TOUTES les erreurs signalées. Termine seulement quand `all_ok` est vrai.

Syntaxe attendue :
- `package 'NomProjet' { private import ScalarValues::*; ... }`
- `port def PowerPort;` `port def SignalPort;` `port def MechanicalPort;` … selon les flux réels.
- `part def Bloc { in port p_x_in : SignalPort; out port p_y_out : PowerPort; }`
- Un bloc système unique qui compose les sous-systèmes (hiérarchie BDD) et les relie (IBD) :
  `part def NomSysteme { part a : A; part b : B; connect a.p_out to b.p_in; }`
- `requirement def 'REQ-01' { doc /* texte de l'exigence */ }` pour CHAQUE exigence d'Input1, puis `satisfy 'REQ-01' by <bloc qui la réalise>;`.
- Comportement décrit (modes, états) : `state def Modes { entry; then Repos; state Repos; state Marche; transition t1 first Repos accept CmdMarche then Marche; ... }` avec un `attribute def CmdMarche;` par déclencheur. Chaque état doit être atteignable et chaque changement d'état doit avoir sa transition.
- Séquence de fonctions décrite : `action def Cycle { action a1; action a2; first a1 then a2; }`.

Règles de modélisation :
- Chaque composant d'Input1 a son `part def` dont le nom est EXACTEMENT celui donné dans `required_part_defs` (ne le raccourcis pas, ne le modifie pas) ; il est utilisé dans le bloc système.
- Un bloc n'est jamais relié à lui-même : un flux va toujours d'une partie vers une autre.
- Chaque partie du bloc système est reliée au reste par au moins un flux réel (énergie, signal, effort mécanique, matière). Exemple : un actionneur transmet un effort à l'élément qu'il entraîne.
- Un flux va d'un port `out` vers un port `in` du même type. Chaque flux entrant a son propre port `in` : deux signaux différents n'arrivent jamais sur le même port.
- N'écris un attribut numérique que si la valeur figure dans la source, une réponse utilisateur ou une hypothèse approuvée. Une inconnue n'est jamais écrite 0.0.
- N'invente ni composant, ni état, ni transition absents de la source ; s'il manque une information indispensable, termine par un message commençant par « BLOQUÉ : » qui dit ce qui manque.
- Pour une évolution (instructions), modifie seulement les blocs concernés et garde le reste du modèle actuel."""

TOOLS: list[dict[str, Any]] = [
    {
        "name": "check_sysml",
        "description": "Agent 4 : vérifie grammaire, structure, traçabilité et provenance du modèle complet.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"sysml_code": {"type": "STRING", "description": "Modèle SysML v2 complet."}},
            "required": ["sysml_code"],
        },
    },
]


def run_modeler(session: Any, instructions: str = "", *, max_steps: int = 8) -> dict[str, Any]:
    if session.input1 is None:
        return {"ok": False, "error": "Input1 absent : lancer d'abord l'Agent 2."}
    payload = {
        "input1": session.input1.model_dump(),
        "required_part_defs": {c.name: sysml_identifier(c.name) for c in session.input1.components},
        "source_specification": session._source_specification,
        "user_clarifications": session._confirmed_clarifications,
        "approved_assumptions": session._approved_assumptions,
        "current_sysml_code": session.sysml_code or None,
        "instructions": instructions,
    }
    result = run_agent_loop(
        client=session._get_client(),
        system_prompt=PROMPT,
        contents=[{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
        tools=TOOLS,
        tool_handlers={"check_sysml": session._logged(AGENT_NAME, "check_sysml", session._tool_check_sysml)},
        max_steps=max_steps,
    )
    report = session.last_check or {}
    out: dict[str, Any] = {
        "ok": bool(report.get("all_ok")),
        "steps_used": result.steps_used,
        "message": result.final_text,
    }
    if not out["ok"]:
        out["remaining_errors"] = session.blocking_issues()
    return out

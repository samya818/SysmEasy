"""Agent 2 (guichet unique) : turns the specification into a versioned Input1."""

from __future__ import annotations

import json
from typing import Any

from sysmeasy.contracts.agent_loop import run_agent_loop

AGENT_NAME = "Agent 2 (élicitation)"

PROMPT = """Tu es l'Agent 2 de SysmEasy : le guichet unique des exigences.
À partir du cahier des charges, des réponses de l'utilisateur et des arbitrages déjà validés, tu produis le contrat Input1 en appelant `save_input1`.

Règles :
- Une exigence par besoin vérifiable, identifiants REQ-01, REQ-02… Reformule pour qu'elle soit testable, sans ajouter de valeur absente de la source.
- `components` : les sous-systèmes fonctionnels et les éléments physiques nécessaires (alimentation, actionneurs, capteurs, commande, éléments entraînés…), chacun avec une courte description de son rôle.
- Ne mets dans `assumptions` que des hypothèses présentes dans `approved_assumptions`.
- Si une information indispensable à la modélisation manque (et qu'elle ne figure pas dans les réponses utilisateur), appelle `request_clarification` avec des questions courtes au lieu d'inventer.
- Si `current_input1` existe et que `instructions` décrit une modification, appelle `save_input1` avec le contrat complet mis à jour (la version s'incrémente).
Termine par une phrase de synthèse."""

TOOLS: list[dict[str, Any]] = [
    {
        "name": "save_input1",
        "description": "Enregistre ou met à jour Input1 (nouvelle version).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "project_name": {"type": "STRING"},
                "description": {"type": "STRING", "description": "Contexte et mission en texte libre."},
                "requirements": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {"id": {"type": "STRING"}, "text": {"type": "STRING"}},
                        "required": ["id", "text"],
                    },
                },
                "components": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {"name": {"type": "STRING"}, "description": {"type": "STRING"}},
                        "required": ["name"],
                    },
                },
                "ambiguities": {"type": "ARRAY", "items": {"type": "STRING"}},
                "assumptions": {"type": "ARRAY", "items": {"type": "STRING"}},
            },
            "required": ["project_name", "description", "requirements"],
        },
    },
    {
        "name": "request_clarification",
        "description": "Signale à l'orchestrateur les informations manquantes à demander à l'utilisateur.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"questions": {"type": "ARRAY", "items": {"type": "STRING"}}},
            "required": ["questions"],
        },
    },
]


def run_elicitation(session: Any, instructions: str = "", *, max_steps: int = 6) -> dict[str, Any]:
    collected: list[str] = []
    version_before = session.input1.version if session.input1 else None

    def _request(questions: list[str]) -> dict[str, Any]:
        cleaned = [str(q).strip() for q in questions if str(q).strip()]
        if not cleaned:
            return {"ok": False, "error": "Aucune question fournie."}
        collected.extend(cleaned)
        return {"ok": True, "recorded": len(cleaned)}

    payload = {
        "source_specification": session._source_specification,
        "user_clarifications": session._confirmed_clarifications,
        "non_blocking_gaps": session._review_ambiguities,
        "approved_assumptions": session._approved_assumptions,
        "current_input1": session.input1.model_dump() if session.input1 else None,
        "instructions": instructions,
    }
    result = run_agent_loop(
        client=session._get_client(),
        system_prompt=PROMPT,
        contents=[{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
        tools=TOOLS,
        tool_handlers={
            "save_input1": session._logged(AGENT_NAME, "save_input1", session._tool_save_input1),
            "request_clarification": session._logged(AGENT_NAME, "request_clarification", _request),
        },
        max_steps=max_steps,
    )
    version_after = session.input1.version if session.input1 else None
    if collected:
        return {"status": "needs_user", "questions": collected}
    if version_after and version_after != version_before:
        return {
            "status": "saved",
            "input1_version": version_after,
            "requirements": [r.id for r in session.input1.requirements],
            "components": [c.name for c in session.input1.components],
        }
    return {"status": "failed", "message": result.final_text or "Input1 non enregistré."}

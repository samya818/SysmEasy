"""Agent 6 (revue sémantique) : independent review of the model against the source.

Layer 1 is deterministic (Agent 4 report). Layer 2 is this LLM agent: it judges what
rules cannot see (is the requirement really realised, are flows physically sound, does
the behaviour match the described operation) and must cite the exact element / REQ id.
"""

from __future__ import annotations

import json
from typing import Any

from sysmeasy.contracts.agent_loop import run_agent_loop

AGENT_NAME = "Agent 6 (revue)"

PROMPT = """Tu es l'Agent 6 de SysmEasy : relecteur indépendant d'un modèle SysML v2.
Tu reçois le cahier des charges, les réponses de l'utilisateur, Input1, le modèle et le rapport déterministe de l'Agent 4.
Vérifie ce que les règles automatiques ne voient pas :
1. Chaque exigence est-elle réellement réalisée par l'élément qui la `satisfy` (pas seulement un lien) ?
2. Ancrage strict dans la source (zéro invention) : chaque `part def`, `part`, port, liaison, `state def`, état, transition, `action def` et action est-il explicitement justifié par le cahier des charges, les réponses utilisateur ou une hypothèse approuvée ? Signale comme bloquant tout sous-système, état générique ou séquence d'actions inventé hors source (notamment les blocs matériels inventés pour un pur workflow/calcul, ou les `state def`/`action def` ajoutés sans justification).
3. Hiérarchie, spécialisations, multiplicités et liaisons (flux orientés ou connexions symétriques) correspondent-ils à la structure et à la physique décrites dans la source ?
4. Si des états/transitions ou actions/décisions/boucles sont décrits dans la source, leurs déclencheurs, gardes, actions d'entrée/sortie et retours sont-ils fidèles ?
5. Chaque valeur littérale (numérique ou chaîne de caractères entre guillemets) provient-elle explicitement de la source, des réponses utilisateur ou d'une hypothèse approuvée ?
Appelle `submit_review` une seule fois. Chaque problème cite l'élément exact du modèle (et le REQ-XX concerné s'il y en a un) et une correction précise. Verdict `conforme` uniquement s'il n'y a aucun problème bloquant. N'invente pas de problème."""

TOOLS: list[dict[str, Any]] = [
    {
        "name": "submit_review",
        "description": "Soumet le verdict de revue sémantique.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "verdict": {"type": "STRING", "description": "conforme ou non_conforme"},
                "issues": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "element": {"type": "STRING"},
                            "req_id": {"type": "STRING"},
                            "problem": {"type": "STRING"},
                            "fix": {"type": "STRING"},
                            "blocking": {"type": "BOOLEAN"},
                        },
                        "required": ["element", "problem", "fix"],
                    },
                },
            },
            "required": ["verdict", "issues"],
        },
    },
]


def run_reviewer(session: Any, *, max_steps: int = 4) -> dict[str, Any]:
    if session.input1 is None or not session.sysml_code.strip():
        return {"ok": False, "error": "Rien à relire : Input1 et un modèle vérifié sont nécessaires."}
    req_ids = {r.id for r in session.input1.requirements}
    submitted: dict[str, Any] = {}

    def _submit(verdict: str, issues: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        verdict = str(verdict).strip().lower()
        if verdict not in ("conforme", "non_conforme"):
            return {"ok": False, "error": "verdict doit valoir 'conforme' ou 'non_conforme'."}
        clean: list[dict[str, Any]] = []
        for issue in issues or []:
            rid = str(issue.get("req_id") or "").strip()
            if rid and rid not in req_ids:
                return {"ok": False, "error": f"{rid} n'existe pas dans Input1 : cite un identifiant réel ou laisse req_id vide."}
            if not str(issue.get("element") or "").strip() or not str(issue.get("problem") or "").strip():
                return {"ok": False, "error": "Chaque problème doit citer un élément et décrire le problème."}
            clean.append({
                "element": str(issue["element"]).strip(),
                "req_id": rid,
                "problem": str(issue["problem"]).strip(),
                "fix": str(issue.get("fix") or "").strip(),
                "blocking": bool(issue.get("blocking", True)),
            })
        if verdict == "conforme" and any(i["blocking"] for i in clean):
            return {"ok": False, "error": "Verdict 'conforme' incompatible avec un problème bloquant."}
        submitted.update({"verdict": verdict, "issues": clean})
        return {"ok": True}

    payload = {
        "source_specification": session._source_specification,
        "user_clarifications": session._confirmed_clarifications,
        "input1": session.input1.model_dump(),
        "sysml_code": session.sysml_code,
        "agent4_report": session.last_check,
    }
    run_agent_loop(
        client=session._get_client(),
        system_prompt=PROMPT,
        contents=[{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
        tools=TOOLS,
        tool_handlers={"submit_review": session._logged(AGENT_NAME, "submit_review", _submit)},
        max_steps=max_steps,
    )
    if not submitted:
        review = {"verdict": "non_conforme", "issues": [], "error": "L'Agent 6 n'a pas soumis de revue valide."}
    else:
        review = dict(submitted)
    deterministic = session.blocking_issues()
    if deterministic:
        review["verdict"] = "non_conforme"
        review["deterministic_errors"] = deterministic
    session.record_review(review)
    return review

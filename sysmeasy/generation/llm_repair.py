"""LLM-driven SysML v2 repair loop and semantic completion (Agent 3 & Agent 4 & Agent 6).

Implements the Livrable 2 design choices:
- Choice 1 & Role Agent 3/4: Fast ANTLR4 syntax repair loop (< 50ms parser feedback)
- TTool-AI (p. 6): Clean context reset on repair to prevent error-cascading
- Choice 10 (p. 12): Semantic satisfaction completion cycle with proof by REQ-ID
- Choice 8 (p. 11): Lucid stop after max 2 attempts to avoid infinite loops
"""

from __future__ import annotations

import re
from typing import Callable, Mapping, Any
from sysmeasy.contracts.llm_provider import LLMProvider


def clean_sysml_fences(content: str) -> str:
    """Strip markdown code fences and extraneous text returned by LLMs."""
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def repair_sysml_syntax(
    code: str,
    diagnostics: list[str],
    provider: LLMProvider,
    *,
    project_name: str = "",
    conops: str = "",
    components: list[dict[str, Any]] | None = None,
    requirements: list[dict[str, Any]] | None = None,
    rules_memo: list[str] | None = None,
) -> str:
    """Repair SysML v2 syntax using an isolated clean-context prompt (TTool-AI reset + 2-level memory)."""
    memo_lines = []
    if project_name:
        memo_lines.append(f"Système cible : {project_name}")
    if conops:
        memo_lines.append(f"Mission / ConOps : {conops[:200]}")
    if components:
        comp_names = [c.get("name", "") for c in components if c.get("name")]
        if comp_names:
            memo_lines.append(f"Composants obligatoires à conserver (part def) : {', '.join(comp_names)}")
    if requirements:
        req_ids = [r.get("id", "") for r in requirements if r.get("id")]
        if req_ids:
            memo_lines.append(f"Exigences obligatoires à conserver (requirement def / satisfy) : {', '.join(req_ids)}")
    if rules_memo:
        memo_lines.extend(rules_memo)

    memo_text = ""
    if memo_lines:
        memo_text = "\n\nContexte d'ingénierie & Mémoire durable Orchestrateur :\n" + "\n".join(f"- {m}" for m in memo_lines)

    system_prompt = (
        "Tu es l'Agent 3 (Architecte SysML v2). Ta tâche est de corriger les erreurs de syntaxe SysML v2 "
        "signalées par le compilateur ANTLR (Agent 4) en respectant scrupuleusement le contexte système fourni par l'Orchestrateur.\n"
        "Règles strictes :\n"
        "1. Respecte la grammaire OMG SysML v2 (accolades appariées, points-virgules en fin d'attributs/satisfy).\n"
        "2. Conserve TOUS les 'part def', 'requirement def', 'port' in/out et relations 'satisfy' cités dans le contexte.\n"
        "3. Ne supprime aucun composant ni aucune exigence pour masquer une erreur.\n"
        "4. Réponds UNIQUEMENT avec le code SysML v2 brut corrigé, sans texte conversationnel, sans balises markdown."
        f"{memo_text}"
    )

    diagnostics_formatted = "\n".join(f"- {d}" for d in diagnostics[:8])
    user_prompt = (
        f"Voici le code SysML v2 comportant des erreurs de syntaxe :\n\n"
        f"```sysml\n{code}\n```\n\n"
        f"Diagnostics d'erreurs retournés par ANTLR4 :\n"
        f"{diagnostics_formatted}\n\n"
        f"Corrige le code pour qu'il soit syntaxiquement valide tout en préservant l'intégrité de l'architecture."
    )

    resp = provider.complete(system_prompt, user_prompt, temperature=0.0)
    repaired = clean_sysml_fences(resp.content)
    if len(repaired) < 50 or "package" not in repaired:
        return code
    return repaired


def make_llm_repair_fn(
    provider: LLMProvider,
    *,
    project_name: str = "",
    conops: str = "",
    components: list[dict[str, Any]] | None = None,
    requirements: list[dict[str, Any]] | None = None,
    rules_memo: list[str] | None = None,
) -> Callable[[str, list[str]], str]:
    """Create a repair callback compatible with generate_with_repair enriched with full context."""
    def _repair(code: str, diagnostics: list[str]) -> str:
        return repair_sysml_syntax(
            code,
            diagnostics,
            provider,
            project_name=project_name,
            conops=conops,
            components=components,
            requirements=requirements,
            rules_memo=rules_memo,
        )
    return _repair


def complete_sysml_satisfaction(
    sysml_code: str,
    missing_req_ids: list[str],
    root_name: str,
) -> str:
    """Deterministically inject missing satisfy links into the root assembly block (Choice 10, p. 12)."""
    if not missing_req_ids:
        return sysml_code

    new_satisfy_lines = [f"        satisfy '{req_id}' by {root_name};" for req_id in missing_req_ids]
    insert_block = "\n".join(new_satisfy_lines)

    root_pattern = re.compile(rf"(part\s+def\s+{re.escape(root_name)}\s*\{{[^}}]*?)(\s*\}})", re.DOTALL)
    match = root_pattern.search(sysml_code)
    if match:
        body = match.group(1).rstrip()
        closing = match.group(2)
        replacement = f"{body}\n{insert_block}\n    {closing.strip()}"
        return sysml_code[:match.start()] + replacement + sysml_code[match.end():]

    last_brace_idx = sysml_code.rfind("}")
    if last_brace_idx != -1:
        prefix = sysml_code[:last_brace_idx].rstrip()
        return f"{prefix}\n    // Complétion sémantique Agent 6 -> Agent 3 (Livrable 2)\n{insert_block}\n}}\n"

    return sysml_code

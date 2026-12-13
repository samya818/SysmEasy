"""LLM-driven SysML diagram selector grounded in M. Motte's MBSE methodologies.

Encodes the diagram selection principles from:
  - MagicGrid (Aleksandraviciene & Morkevicius, 2021):
      * Problem Domain (Black-box): System Context (ibd/bdd), Use Cases (uc), Scenarios (act)
      * Solution Domain: Structure (ibd), Behavior (stm for modes/states, act for flows), Parameters (par)
  - HarmonySE (Hoffmann, IBM Rhapsody Deskbook):
      * Requirements -> Functional Analysis (act/sd/stm) -> Architecture Design (bdd/ibd)
  - ARCADIA (Roques, Capella):
      * Operational / System / Logical / Physical layers & functional/energy exchanges
  - Guo et al. (CECNet 2022) & Elaasar et al. (MBSE Survey 2025):
      * Choose 2 to 4 complementary, readable views suited to stakeholders.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from sysmeasy.contracts.llm_provider import LLMProvider, detect_env_llm_provider
from sysmeasy.livrable2_pipeline import Livrable2Result

VALID_DIAGRAM_TYPES = ("general", "context_bdd", "req", "uc", "ibd", "stm", "act", "seq", "par")

MOTTE_METHODOLOGY_PROMPT = """Tu es un architecte MBSE expert en méthodologies génériques MagicGrid, HarmonySE et ARCADIA.
N'utilise pas une règle fondée sur des mots-clés ou des exemples.
Analyse la sémantique du cahier des charges et du modèle validé.

Choisis 1 à 4 vues complémentaires, sans redondance et sans dépasser 4 vues.
Si l'utilisateur demande explicitement une vue unique ou un diagramme unique, retourne exactement 1 vue.
Si une vue est déjà suffisante pour représenter toute l'information demandée, n'en ajoute pas d'autres pour paraître plus complet.
Choisis la vue qui représente le concept principal du modèle :
- `act` : opérations, successeurs, décisions, boucles, calculs ou échanges temporels ;
- `ibd` : interfaces, ports, flux ou connexions entre usages ;
- `stm` : états, modes ou transitions explicitement modélisés ;
- `context_bdd` ou `general` : hiérarchie, composition, structure ou spécialisation ;
- `seq` : interactions ordonnées entre participants ;
- `req` : exigences paramétrées et satisfaction, surtout si la traçabilité est essentielle ;
- `uc` : acteurs externes et cas d'utilisation distincts ;
- `par` : uniquement pour les budgets numériques essentiels.

N'ajoute une vue secondaire que si elle apporte une information absente de la vue principale.
Une vue complète est préférable à plusieurs vues redondantes.
Ne fais pas passer une opération algorithmique pour une architecture matérielle.
Ne crée pas de modes ou d'étapes pour enrichir le modèle.
Toute vue doit représenter uniquement le modèle validé existant.
N'invente aucun composant, port, état, action, exigence, valeur ou relation absent du modèle validé.
Pour ACT, utilise uniquement les actions réelles du modèle ; pour STM, utilise uniquement les états réels.
MagicGrid peut être choisi comme méthode générale, mais le choix final reste fondé sur le modèle et la demande.

Réponds UNIQUEMENT en JSON valide sans jargon technique :
{
  "methodology": "MagicGrid" | "HarmonySE" | "ARCADIA",
  "diagrams": [
    {
      "type": "general|context_bdd|req|uc|ibd|stm|act|seq|par",
      "title": "Titre court en français",
      "comment": "1 phrase simple et claire expliquant ce que montre ce schéma.",
      "layout_direction": "RIGHT" | "DOWN",
      "states": ["optionnel pour stm: État 1", "État 2", "État 3"],
      "transitions": ["optionnel pour stm: déclencheur 1", "déclencheur 2"]
    }
  ]
}"""


@dataclass(frozen=True)
class DiagramSpec:
    """Single selected diagram specification."""

    type: str
    title: str
    comment: str
    states: list[str] = field(default_factory=list)
    transitions: list[str] = field(default_factory=list)
    layout_direction: str = "RIGHT"
    aspect_ratio: float = 2.0


@dataclass(frozen=True)
class DiagramPlan:
    """Selected methodology and ordered list of diagrams (1 to 4)."""

    methodology: str
    diagrams: list[DiagramSpec]


def _build_spec_summary(result: Livrable2Result, raw_prompt: str) -> str:
    reqs = "; ".join(f"{r['id']}: {r['target']} ({r['comparator']} {r['numerical_val']} {r['unit']})" for r in result.requirements[:10])
    comps = ", ".join(f"{c.get('label', c['name'])} ({c['mass_kg']}kg, {c['power_w']}W)" for c in result.components[:10])
    return (
        f"Projet: {result.project_name}\n"
        f"Mission: {result.conops}\n"
        f"Exigences ({len(result.requirements)}): {reqs}\n"
        f"Composants ({len(result.components)}): {comps}\n"
        f"Bilan physique: masse={result.total_mass_kg}kg, puissance={result.total_power_w}W, autonomie={result.autonomy_min}min\n"
        f"Extrait CDC: {raw_prompt[:600]}"
    )


def _parse_llm_plan(raw_json: str) -> DiagramPlan | None:
    match = re.search(r"\{.*\}", raw_json, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None

    methodology = str(data.get("methodology", "MagicGrid"))
    items = data.get("diagrams", [])
    specs: list[DiagramSpec] = []
    seen: set[str] = set()
    for item in items:
        dtype = str(item.get("type", "")).strip()
        if dtype in VALID_DIAGRAM_TYPES and dtype not in seen:
            seen.add(dtype)
            raw_dir = str(item.get("layout_direction", "RIGHT")).strip().upper()
            layout_dir = raw_dir if raw_dir in ("RIGHT", "DOWN") else "RIGHT"
            specs.append(DiagramSpec(
                type=dtype,
                title=str(item.get("title", dtype)).strip()[:90],
                comment=str(item.get("comment", "")).strip()[:260],
                states=[str(s).strip()[:32] for s in (item.get("states") or [])[:4]],
                transitions=[str(t).strip()[:48] for t in (item.get("transitions") or [])[:4]],
                layout_direction=layout_dir,
            ))
    if not specs:
        return None
    return DiagramPlan(methodology=methodology, diagrams=specs[:4])


def _heuristic_motte_plan(result: Livrable2Result, raw_prompt: str) -> DiagramPlan:
    """Deterministic, domain-independent fallback for diagram selection."""
    text = f"{result.conops} {raw_prompt}".lower()
    explicit_single = any(p in text for p in (
        "vue unique", "un seul diagramme", "une seule vue", "diagramme unique",
    ))
    has_modes = any(k in text for k in ("mode", "état", "etat", "transition", "décision de mode"))
    has_actions = any(k in text for k in (
        "étape", "workflow", "opération", "operation", "boucle", "branche",
        "succession", "calcul", "decision", "décision",
    ))
    has_budgets = (
        result.total_mass_kg > 0
        or result.total_power_w > 0
        or result.autonomy_min is not None
        or any(r["unit"] in ("kg", "min", "W") for r in result.requirements)
    )
    has_multi_components = len(result.components) >= 2

    diagrams: list[DiagramSpec] = [
        DiagramSpec(
            type="context_bdd",
            title=f"Vue d'ensemble — {result.project_name}",
            comment=f"Situe {result.project_name} dans son environnement opérationnel avec ses interfaces externes et exigences principales.",
        )
    ]

    if not explicit_single and has_multi_components:
        diagrams.append(DiagramSpec(
            type="ibd",
            title="Architecture interne et échanges",
            comment=f"Présente les {len(result.components)} sous-systèmes identifiés et les flux physiques ou de commande qui les relient.",
        ))

    if not explicit_single and has_modes:
        diagrams.append(DiagramSpec(
            type="stm",
            title="Modes de fonctionnement et transitions",
            comment="Décrit les états opérationnels du système et les conditions de passage d'un mode à l'autre.",
        ))
    elif not explicit_single and has_actions:
        diagrams.append(DiagramSpec(
            type="act",
            title="Déroulement fonctionnel",
            comment="Illustre l'enchaînement des fonctions principales assurées par le système.",
        ))

    if not explicit_single and has_budgets and len(diagrams) < 4:
        diagrams.append(DiagramSpec(
            type="par",
            title="Bilan des budgets (masse et énergie)",
            comment=f"Synthétise la répartition de la masse ({result.total_mass_kg:.1f} kg) et de l'énergie ({result.total_power_w:.0f} W) par rapport aux limites.",
        ))

    methodology = "HarmonySE" if has_modes and not has_budgets else "MagicGrid"
    return DiagramPlan(methodology=methodology, diagrams=diagrams[:4])


def select_diagrams(
    result: Livrable2Result,
    raw_prompt: str = "",
    provider: LLMProvider | None = None,
    *,
    strict_llm: bool = False,
    override_gemini_key: str | None = None,
) -> DiagramPlan:
    """Ask the LLM (or Motte-rule fallback if strict_llm=False) which 2-4 diagrams to render."""
    if override_gemini_key and provider is None:
        active_provider = detect_env_llm_provider(override_gemini_key=override_gemini_key)
    else:
        active_provider = provider or detect_env_llm_provider()
    if active_provider is None:
        if strict_llm:
            raise RuntimeError("Aucune clé API LLM configurée pour le choix des diagrammes.")
        return _heuristic_motte_plan(result, raw_prompt)
    try:
        summary = _build_spec_summary(result, raw_prompt)
        resp = active_provider.complete(MOTTE_METHODOLOGY_PROMPT, summary, temperature=0.0)
        plan = _parse_llm_plan(resp.content)
        if plan is not None:
            return plan
        if strict_llm:
            raise RuntimeError("Le LLM n'a pas renvoyé un plan de diagrammes valide.")
    except Exception as exc:
        if strict_llm:
            raise RuntimeError(f"Erreur LLM (sélection de diagrammes) : {exc}") from exc
    return _heuristic_motte_plan(result, raw_prompt)

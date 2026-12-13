"""Agent 3 (modélisation) : writes and repairs the SysML v2 model until Agent 4 accepts it."""

from __future__ import annotations

import json
from typing import Any

from sysmeasy.contracts.agent_loop import run_agent_loop
from sysmeasy.methodology.diagram_selector import VALID_DIAGRAM_TYPES
from sysmeasy.verification.sysml_model import sysml_identifier

AGENT_NAME = "Agent 3 (modélisation)"

PROMPT = """Tu es l'Agent 3 de SysmEasy : tu écris le modèle SysML v2 textuel à partir d'Input1 et de la source.
Après chaque version complète du modèle, appelle `check_sysml` (Agent 4 : grammaire ANTLR, règles structurelles, traçabilité, provenance des attributs) et corrige TOUTES les erreurs signalées. Termine seulement quand `all_ok` est vrai.

Syntaxe SysML v2 supportée (choisis uniquement les constructions que la source justifie) :
- Package et imports : `package '<NomProjet>' { private import ScalarValues::*; ... }` (ajoute `ISQ::*;` / `SI::*;` si grandeurs physiques).
- Exigences et traçabilité (pour chaque exigence présente dans Input1 ; n'ajoute pas d'exigences lorsqu'elles ne sont pas demandées) :
  Sépare toujours `requirement def`, `requirement usage`, `part usage` et satisfaction (strictement requis pour la portabilité SysML v2 / CATIA Magic) :
  `requirement def REQ_01 { doc /* texte de l'exigence */ }`
  `requirement req01 : REQ_01;`
  `part systemAssemblyInstance : <SystemPartDef>;`
  `satisfy req01 by systemAssemblyInstance;`
  N'utilise JAMAIS directement une `requirement def` ni une `part def` dans `satisfy` (les deux côtés de `satisfy ... by ...` doivent être des usages).
  Utilise exactement le même identifiant dans `requirement def <ID>` et `requirement <u_id> : <ID>;` (sans tiret ni guillemet, ex. `REQ_01`) ; le libellé humain `REQ-01` peut rester dans `doc`.
  Une exigence paramétrée peut aussi porter `subject <x> : <Type>;`, `attribute ...;`, `require constraint { ... }`, `assume constraint { ... }`.
- Structure, spécialisation, composition imbriquée et multiplicités :
  `attribute def <TypeAttr> { ... }`, `item def <Item>;`, `part def <SousType> :> <Base>;`, `ref part <r> : <Type>;`.
  Composition imbriquée avec multiplicités quand la source décrit des sous-ensembles ou quantités :
  `part def <Systeme> { part <sous> : <Sous>[1] { part <elem> : <Elem>[2]; } }`
- Liaisons et ports :
  * Assemblage mécanique ou connexion symétrique sans flux orienté : `connection def <Liaison> { end <a_end> : <TypeA>[1]; end <b_end> : <TypeB>[1]; }` ou `connect <a> to <b>;` directement (sans inventer de ports directionnels).
  * Port composite bidirectionnel (flux multiples + attributs sur une même interface) : `port def <PortA> { attribute <attr> : <Type>; out item <fluxOut> : <Item>; in item <fluxIn> : <Item>; }` et `interface def <Itf> { end <p1> : <PortA>; end <p2> : <PortB>; }`.
  * Ports directionnels typés (`port def <TypePort>;`, `in port` / `out port`, `connect <a>.<p_out> to <b>.<p_in>;`) quand la source décrit des flux orientés entre sous-systèmes ; un port `in` distinct par flux entrant.
- Comportement par actions (UNIQUEMENT si la source décrit un enchaînement d'actions, un workflow, une boucle ou un calcul) :
  `action def <Workflow> { in <x> : <Type>; out <y> : <Type>; action <etape1> : <Op1>; action <etape2> : <Op2>; first <etape1> then <etape2>; }`
  Quand la source décrit explicitement une condition (si / lorsque / seuil), une répétition (jusqu'à / boucle) ou un transfert de donnée entre étapes, modélise-les explicitement plutôt qu'en simple suite linéaire :
  * Paramètres et flux : `action def <Op> { in <x> : <Type>; out <y> : <Type>; }` et `flow from <a.y> to <b.x>;` (ou `in <p> = <a.y>;`).
  * Boucle conditionnelle (respecte exactement `first start;`, `then merge`, et `then decide;` pour relier chaque nœud) :
    ```
    first start;
    then merge <Boucle>;
    then action <etape> : <Op> { out <v> : <Type>; }
    then decide;
        if <etape.v> <op> <seuil> then <branche1>;
        if <etape.v> <op2> <seuil> then <branche2>;
    action <branche1> : <Op1>;
    then <Boucle>;
    action <branche2> : <Op2>;
    then done;
    ```
  Tu peux aussi utiliser `for <i> in 1..<N> { ... }`, `assign ... := ...;`, `calc def <F> { ... }`, `constraint def <C> { ... }`.
- Machine à états (UNIQUEMENT si la source décrit des états, modes et transitions) :
  `attribute def <Evenement>;` puis `state def <NomMachine> { entry; then <EtatInitial>; state <Etat1> { entry <op>; do action <act>; exit action <fin>; } state <Etat2>; transition <t> first <Etat1> accept <Evenement> then <Etat2>; }` (ou `accept after ...`, `accept at ...`).

Règles strictes anti-invention :
- Sépare les définitions de leurs usages : `part def X`, puis `part x : X;`.
- Avant tout `satisfy`, crée le usage de l'exigence et le usage concret de la cible.
- Toute partie, exigence ou port lié par une relation doit exister comme usage ou avoir été déclaré comme cible valide.
- Déclare chaque type de port avant son utilisation : `port def ElectricalPort;`, puis `out port p : ElectricalPort;`.
- Si aucune interface typée n'est décrite, utilise un port non typé au lieu d'inventer `ElectricalPort`, `DataPort` ou une autre classe.
- Ne duplique aucun import `ScalarValues::*`; utilise uniquement les librairies dont les types sont justifiés.
- Ne génère aucune ligne de vue propriétaire CATIA/DS ou directive graphique liée à l'interface.
- Chaque élément de `required_part_defs` (si non vide) doit apparaître dans le modèle avec ce nom exact.
- Si `required_part_defs` est vide et que la source décrit seulement un workflow, un calcul, des contraintes ou une machine à états, ne fabrique PAS de `part def` matériels artificiels.
- Ne crée pas de `state def` ou `action def` simplement parce que le texte contient les mots « système », « charge », « contrôle », « cycle » ou « processus ».
- Ne crée pas de `part def`, `port`, sous-système ou flux pour représenter une idée purement logique ou algorithmique.
- Crée une action uniquement si une opération ou une succession d'opérations est présente dans la source ou les clarifications approuvées.
- Crée une machine à états uniquement si des états, modes ou transitions explicites sont présents.
- Ne déduis pas de valeurs numériques absentes. N'ajoute pas d'exigences lorsqu'elles ne sont pas demandées.
- N'ajoute ni `part def`, ni port, ni `state def`, ni `action def`, ni attribut (numérique ou chaîne entre guillemets) absent de la source, des réponses utilisateur ou des hypothèses approuvées.
- Une valeur inconnue n'est jamais chiffrée (`0.0` ou chaîne inventée interdite) ; reste symbolique (ex. `attribute <nom> : Real;`).
- Un bloc n'est jamais relié à lui-même ; n'invente pas de flux entre deux parties s'il s'agit d'une simple composition.
- Si une information indispensable manque pour écrire le modèle sans inventer, termine par « BLOQUÉ : ... ».
- Pour une évolution (`instructions`), modifie seulement les blocs concernés et garde le reste du modèle actuel."""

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
    if out["ok"]:
        out["available_views"] = [t for t in VALID_DIAGRAM_TYPES if session._diagram_readiness(t)[0]]
    else:
        out["remaining_errors"] = session.blocking_issues()
    return out

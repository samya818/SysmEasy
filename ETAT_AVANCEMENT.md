# Etat d'avancement du projet SysmEasy

**Version observee :** branche `main`, commit `a203e10`

## 1. Vue d'ensemble

SysmEasy aide un ingenieur a transformer un cahier des charges en texte ou en PDF en un modele SysML v2 et en un rapport PDF. L'utilisateur fournit un besoin, une specification ou un document joint. Le systeme extrait les exigences, les composants, les valeurs numeriques et les zones ambiguës. Il produit ensuite du code SysML v2, des vues d'architecture, des bilans physiques, des avertissements et une chaine d'audit.

Le chemin principal du serveur est `build_canonical_model_from_input()` dans `server.py`. Cette fonction appelle `run_livrable2_pipeline()` puis `select_diagrams()` et `render_selected_diagrams()`. La plateforme propose aussi un mode conversationnel avec clarifications dans `AgentSession.handle_message()`, dans `sysmeasy/contracts/agent_session.py`.

La valeur actuelle du projet est une demonstration de bout en bout, pas seulement un generateur de texte. Les sorties sont reliees a des controles deterministes : extraction de PDF, normalisation du texte, syntaxe ANTLR4, provenance des nombres, bilans physiques, couverture des exigences et traces de hash. Le statut reste limite a des avertissements ou a des verdicts humains quand une information manque.

## 2. Schema du pipeline complet

```mermaid
flowchart TD
    U[Utilisateur : texte ou PDF] --> ENTREE[Entree web ou API]
    ENTREE --> EXTRACT[A1 - Extraction / normalisation]
    EXTRACT --> ELICIT[A2 - Exigences composants et ambiguites]

    ELICIT --> REVIEW{Clarifications bloquantes ?}
    REVIEW -->|Oui| USER[Question a l'utilisateur]
    USER --> ANSWER[Reponse utilisateur]
    ANSWER --> REVIEW
    REVIEW -->|Non| INPUT1[INPUT 1 scelle RFC 8785]

    INPUT1 --> A3[A3 - Generation du code SysML v2]
    A3 --> A4{A4 - Validation ANTLR4}
    A4 -->|Erreur| REPAIR[Reparation LLM du code]
    REPAIR --> A4
    A4 -->|Code valide| M5[M5 - Calculs physiques]

    M5 --> A6A[A6a - Oracle formel deterministe]
    A6A --> A6B[A6b - Revue cognitive ISO 29148]
    A6B --> SAT[Satisfy recall >= 95 pourcents]
    SAT -->|Exigence manquante| SATFIX[Ajout deterministe des liens satisfy]
    SATFIX --> SAT
    SAT --> A7[A7 - Verdict final]

    A7 --> DIAG[Selection et rendu des diagrammes]
    DIAG --> PDF[Rapport PDF]
    PDF --> FINAL{Verdict visible}
```

Dans le pipeline principal, la reparation syntaxique est limitee a deux essais dans `run_livrable2_pipeline()` en plus du code initial. Dans le mode agentique, `run_agent_loop()` limite la conversation a douze étapes au maximum et peut s'arrêter avec « Limite d'étapes atteinte ».

## 3. Pipeline detaille etape par étape

| Étape | Ce qui entre | Ce qui sort | Brique utilisee |
|---|---|---|---|
| Entree web | Texte, nom de fichier et contenu de PDF base64 | Texte exploitable | `/api/run-pipeline` et `/api/chat` dans `server.py` |
| A1 Extraction | PDF ou texte | Blocs de texte avec page et position | `extract_pdf_spans()` dans `sysmeasy/extraction/pdf_extractor.py` |
| Découpage | Blocs extraits | Morceaux de 200 mots maximum | `chunk_spans()` dans `sysmeasy/extraction/spatial_chunker.py` |
| A2 Elicitation | Texte normalise | Exigences, composants, connexions, ambiguites | `parse_cdc_to_input1()` dans `sysmeasy/elicitation/nl_parser.py` |
| Sécurisation INPUT 1 | Contenu structure | Empreinte canonique RFC 8785 | `canonical_sha256()` dans `sysmeasy/contracts/jcs_seal.py` |
| Clarification | Cahier des charges et reponses | Lacunes bloquantes ou hypotheses approuvees | `review_specification()` dans `sysmeasy/elicitation/specification_gap_detector.py` |
| A3 Generation | Composants et exigences | Code SysML v2 | `_render_livrable2_sysml()` et le template Jinja2 |
| A4 Syntaxe | Code SysML v2 | Code valide ou diagnostics | `check_sysml_syntax()` dans `sysmeasy/validation/antlr_compiler.py` |
| Réparation | Code invalide et diagnostics | Code corrige ou arrêt après essais | `repair_sysml_syntax()` dans `sysmeasy/generation/llm_repair.py` |
| M5 Physique | Composants, tension et batterie | Masse, puissance, autonomie et alertes | Calculs déterministes dans `run_livrable2_pipeline()` |
| A6a Oracle | INPUT 1 et code SysML | Matrices M0 à M6 et violations | `evaluate_formal_oracle()` dans `sysmeasy/verification/formal_oracle.py` |
| A6b Revue | Exigences et digest ou code complet | Verdict conforme, non conforme ou ambigu | `evaluate_cognitive_oracle()` dans `sysmeasy/review/cognitive_oracle.py` |
| A7 Orchestration | Verdict formel, verdict cognitif | Verdict final et trace | `resolve_truth_table()` et `run_verification_pipeline()` |
| Diagrammes | Résultat et plan choisi | Jusqu'à quatre vues PNG | `select_diagrams()` et `render_selected_diagrams()` |
| Rapport final | Code, diagrammes, alertes | PDF avec vue, couverture et arbitrages | `generate_dynamic_pdf_report()` dans `report_generator.py` |

## 4. Architecture agent par agent

| Agent | Rôle | Entrées | Sorties | Technologie | Type | Fichiers principaux | Échec |
|---|---|---|---|---|---|---|---|
| A1 | Extraire la spécification lisible | Texte ou PDF | Spans, texte normalise, chiffres | PyMuPDF, Unicode NFKC | Déterministe | `extraction/pdf_extractor.py`, `extraction/spatial_chunker.py` | PDF chiffre, tourne ou sans texte utilise `ExtractionError` E-01, E-02 ou E-10 |
| A2 | Transformer le besoin en données structurees | Texte normalise | Exigences, composants, ports, ambiguites | Regex puis LLM hybride | Hybride | `elicitation/nl_parser.py`, `elicitation/text_normalizer.py` | Sans LLM, le parseur regex reste utilise hors mode strict |
| Revue des lacunes | Bloquer les informations qui changent une decision | Besoin et reponses | Questions, citations, hypotheses approuvees | LLM Gemini | LLM | `elicitation/specification_gap_detector.py`, `contracts/agent_session.py` | JSON ou citation invalide entraîne une tentative de correction ; si cela échoue, une erreur de revue est renvoyée |
| A3 | Rendre le code SysML v2 | INPUT 1 | Code SysML | Jinja2 ou construction Python | Hybride | `generation/modeling_agent.py`, `livrable2_pipeline.py`, `templates/rover_system.sysml.j2` | Template absent ou rendu invalide produit `ModelingError` E-11 |
| A3 Reparation | Corriger les erreurs syntaxiques | Code et diagnostics | Nouveau code ou code inchange | Gemini, OpenAI ou Groq | LLM | `generation/llm_repair.py`, `contracts/llm_provider.py` | Après deux réparations max, les erreurs persistent et un message d'arrêt lucide est ajouté |
| A4 | Valider la grammaire SysML v2 | Code SysML | Booléen et diagnostics | ANTLR4 : analyseur syntaxique automatique | Deterministe | `validation/antlr_compiler.py`, `validation/sysml_v2_antlr/` | Source vide ou erreur de grammaire retourne une liste d'erreurs |
| M5 | Calculer les bilans | Composants, tension, batterie | Masse, puissance, autonomie, alertes | Python | Deterministe | `livrable2_pipeline.py`, `verification/physics_calculator.py` | Charge nulle ou donnée manquante évite la division par zéro et ajoute une alerte |
| A6a | Verifier les matrices formelles | INPUT 1 et code | M0 à M6, violations | Analyse regex et comparaisons Python | Deterministe | `verification/formal_oracle.py` | Une matrice échoue entraîne un verdict `FAIL` ou une alerte selon M6 |
| A6b | Evaluer les exigences selon ISO 29148 | Exigences et code | Conforme, non conforme ou ambigu | LLM | LLM | `review/cognitive_oracle.py` | Sortie mal formee devient `AMBIGU` avec code E-09 |
| A6 Satisfy | Controler les liens satisfy | Exigences et code | Pourcentage et code complété | Python | Deterministe | `_compute_satisfy_recall()` dans `livrable2_pipeline.py` | Sous 95 %, les liens manquants sont ajoutés dans le bloc racine |
| A7 | Décider du verdict final | Oracle formel et revue cognitive | Certifie, rejete ou escalade | Table de vérité Python | Déterministe | `orchestrator/orchestrator.py`, `orchestrator/audit_logger.py` | Echec formel prioritaire ; ambigu devient escalade humaine ou blocage humain |
| Selection vues | Choisir les diagrammes | Résultat et cahier | 2 à 4 types | LLM puis règles Motte | Hybride | `methodology/diagram_selector.py` | Sans LLM valide, les règles heuristiques produisent le plan |
| Rendu vues | Dessiner les vues | Code SysML et plan | PNG | PlantUML via Kroki ou serveur PlantUML | Déterministe | `methodology/diagram_renderer.py` | Échec réseau écrit une image PNG fictive de 1 × 1 pixel |
| Rapport PDF | Presenter les résultats | Résumé, vues, alertes | PDF | ReportLab | Deterministe | `report_generator.py` | Erreur de génération est transformée en erreur HTTP 500 |

**À vérifier :** les agents A6a, M5 et le pipeline Livrable 2 sont liés séparément dans le code. Ils ne sont pas tous appelés dans une seule chaîne commune lors de l'endpoint `/api/run-pipeline`. `server.py` reutilise surtout `Livrable2Result`, tandis que `run_verification_pipeline()` existe séparément avec une interface plus complète.

## 5. Cas limites

| Cas | Décision dans le code | Ce que voit l'utilisateur |
|---|---|---|
| Valeur ou contrainte manquante | `_detect_incose_vague_terms()` signale les termes vagues dans `nl_parser.py`. La revue agentique bloque dans `handle_message()` avec `_pending_gaps`. | Une question numérotée demandant une clarification ou une hypothèse approuvée |
| Cahier des charges ambigu | `review_specification()` extrait des lacunes bloquantes avec preuves dans `specification_gap_detector.py`. | Le système met `waiting_for_user=true` et affiche les points à clarifier |
| Contrainte violee | M5 ajoute une alerte de masse ou d'autonomie dans `run_livrable2_pipeline()`. M6 peut produire `SOFT_WARNING` dans `physics_calculator.py`. | Le rapport indique « POINTS À CONFIRMER » et affiche l'avertissement |
| PDF illisible | `extract_pdf_spans()` utilise E-02 pour les pages tournées et E-10 pour les PDF chiffres. `validate_cdc_payload()` bloque le contenu vide ou binaire. | Une erreur HTTP 422 précise `IN-05` ou un code E-01/E-02/E-10 |
| LLM indisponible | `_try_llm_extraction()` peut revenir au parseur regex hors mode strict. `run_livrable2_pipeline()` garde strictement la valeur Python déterministe. | Hors mode strict, une extraction déterministe peut continuer. En mode strict, une erreur HTTP 503 ou RuntimeError est visible |
| Nombre sans provenance | `find_ungrounded_numeric_claims()` bloque `generate_pdf_report()` dans `_tool_generate_pdf_report()`. | Le système refuse le PDF et demande une preuve source ou l'accord explicite de l'utilisateur |
| Erreur ANTLR persistante | `repair_sysml_syntax()` corrige au plus deux fois ; `run_agent_loop()` peut aussi atteindre sa limite d'étapes. | Diagnostics SysML, ou « Limite d'étapes atteinte » |

## 6. Ce qui est solide

- **Suite de tests active :** une execution locale a produit **104 tests réussis**, avec un seul avertissement de deprecation pour l'ancien nom `fitz`.
- **Tests de reproductions :** `tests/test_reproducibility.py` compare les empreintes des exemples de rover v1.0 et v1.1. `tests/test_input1_hash.py` contient les valeurs attendues.
- **Empreinte RFC 8785 :** `canonical_sha256()` utilise JCS dans `jcs_seal.py`. `test_rfc8785_conformance.py` vérifie les nombres et `test_reproducibility.py` vérifie la chaîne v1.0 vers v1.1.
- **Chaine d'audit vérifiable :** `AuditLogger.record()` crée des liens SHA-256 dans `audit_logger.py`. `verify_trace()` vérifie chaque lien et le hash final.
- **Séparation déterministe et LLM :** les bilans physiques, la syntaxe ANTLR4, la provenance numérique, les liens satisfy et les empreintes ne dépendent pas du modèle génératif.
- **Provenance des nombres :** `_tool_check_sysml()` appelle `find_ungrounded_numeric_claims()`. `_tool_generate_pdf_report()` refuse les valeurs numeriques non justifiees.
- **Extraction PDF testee :** `test_span_integrity.py` couvre la page, les boîtes de position, les rotations et le découpage par 200 mots.
- **Arbitrage de cas limites :** `test_cahier_recette_in05.py` vérifie les PDF illisibles et binaires. `test_specification_gap_detector.py` vérifie les preuves exactes et les hypotheses approuvees.

## 7. Critiques

### Gravité élevée
- **Z3 n'est plus utilisé dans le calcul physique principal.** `physics_calculator.py` indique explicitement que les comparaisons sont faites en Python. Ce que le README appelle validation formelle doit être compris comme couverture déterministe, pas comme resolution par Z3.
- **Oracle formel partiellement implemente.** `evaluate_formal_oracle()` compare des expressions avec des expressions régulières. Il ne construit pas un graphe de preuve SMT complet.
- **Le pipeline comporte deux voies distinctes.** `Livrable2Result` et `run_verification_pipeline()` ont des resultats proches mais ne partagent pas complètement la même chaîne d'orchestration.

### Gravité moyenne
- **Le lien HTTP vers Kroki ou PlantUML est externe.** `render_plantuml_to_png()` utilise deux services distants, puis une image PNG minimale si les deux échouent.
- **La qualité de la vue Action reste fragile.** `build_plantuml_source()` construit actuellement l'étape `act` à partir des textes `requirement def`.
- **Le nettoyage du rapport PDF est incomplet.** `normalize_specification_text()` nettoie les formules avant l'élaboration, mais `report_generator.py` ne possède pas de filtre PDF dédié pour les doublons ou les marqueurs Markdown/LaTeX.
- **La revue cognitive dépend d'un appel externe.** `evaluate_cognitive_oracle()` utilise un LLM pour rendre l'avis ISO 29148. Une clé, une connexion ou une réponse invalide modifie le verdict.

### Gravité faible
- **La version du README annonce 52 tests.** Le dépôt contient maintenant 104 tests. La documentation doit être mise à jour.
- **Certains stubs de serveur restent démo.** `plm_state`, les endpoints PLM et les payloads sont principalement des representants statiques ou honnêtes, pas une liaison produit.
- **Quelques résultats sont conserves en mémoire.** `DYNAMIC_REPORTS` et `AGENT_SESSIONS` sont des dictionnaires Python dans `server.py`, donc ils sont perdus au redémarrage.

## 8. Points d'amélioration ciblés

### Point d'amélioration 1 : Visualisation des diagrammes

On n'a pas pu utiliser SysON (Eclipse SysON), qui est le meilleur visualiseur de diagrammes qu'on ait trouvé jusqu'à présent. Le problème est qu'on n'arrive pas à le déployer sur Vercel. On va donc essayer de trouver soit une autre façon de déployer, soit un autre visualiseur meilleur que celui utilisé actuellement. Aujourd'hui, on utilise seulement Matplotlib. Il y a donc un peu d'incohérence entre le code SysML et le diagramme affiché.

**Etat dans le code :** la branche observee utilise déjà PlantUML via Kroki ou le serveur public PlantUML dans `diagram_renderer.py`, avec le standard Matplotlib mentionné dans l'amélioration non confirme dans cette branche. La consistance est cherchee par parsing du code SysML dans `parse_sysml_code()`. L'echec réseau peut produire une image minimale de 1 × 1 pixel.

**Effort estime : moyen.**

### Point d'amélioration 2 : Moteur de rendu SysML v2 (vue Action Flow) et nettoyage du texte avant le PDF

- Le problème actuel : quand le code génère la vue « Action Flow » (le diagramme qui montre l'enchaînement des actions), il affiche les textes des `requirement def`, c'est-à-dire des phrases d'exigences (« Le système doit... ») au lieu des vraies actions du modèle. Analogie : c'est comme si, pour dessiner un organigramme de qui fait quoi, on affichait les règles du règlement intérieur au lieu des noms des employés et de leurs tâches. Le diagramme deviendra fidèle au modèle : il montrera vraiment qui fait quoi et sous quelles contraintes, au lieu d'afficher du texte d'exigence qui n'a rien à y faire.
- Nettoyage du texte avant le PDF. Le problème actuel : avant de générer le PDF final, le texte contient des doublons dans les entrées d'arbitrage (la même décision ou justification répétée plusieurs fois) et des syntaxes brutes Markdown/LaTeX qui ne sont pas interprétées : `$...$` (formule) et `**...**` (gras). Résultat : dans le PDF, on voit littéralement `**important**` ou `$P = C \cdot \omega$` au lieu du rendu attendu. Amélioration : ajouter une étape de prétraitement (un filtre) juste avant l'export PDF.

**Etat dans le code :** le défaut de la vue Action est confirme dans `build_plantuml_source()` : `act` prend `model.requirements[*].doc` comme listes d'étapes. `normalize_specification_text()` retire une partie des marqueurs LaTeX avant le parsing, mais `report_generator.py` ne dedoublonne pas les arbitrages ni ne transforme `**...**` et les formules avant ReportLab.

**Effort estime : moyen.**

### Point d'amélioration 3 : Connexion au PLM

Comprendre bien comment fonctionne la connexion au PLM et à quoi elle sert. Dans cette section, explique d'abord en langage simple ce qu'est un PLM et quel serait son rôle pour ce projet, puis décris ce que le code fait réellement aujourd'hui (mode, endpoints, données exportées) et ce qui reste à clarifier ou à construire.

**Etat dans le code :** un PLM est un système de gestion du cycle de vie des produits. Dans ce projet, il pourrait centraliser les pièces, les exigences, les versions et les droits des équipes. Le code declare dans `server.py` un mode « Sandbox Standalone », un endpoint simulé `https://plm-gateway.internal/oslc/sysmlv2`, une cible Dassault 3DEXPERIENCE ou PTC Windchill et le standard OSLC 3.0 / API OMG SysML v2.

Les endpoints réels sont `/api/plm/status`, `/api/plm/test-connection` et `/api/plm/export-payload/{model_key}` dans `server.py`. `test_plm_connection()` refuse toute vraie connexion quand URL ou jeton manque, et dit qu'un réseau de production nécessite VPN ou proxy. `export_plm_payload()` cree un JSON avec contexte JSON-LD, identifiant, titre, date, deux éléments SysML, un statut EBOM, des invariants déclarés et une mention ANTLR4. Ce contenu est construit par le code, sans appel au PLM réel.

**Reste à vérifier et à construire :** authentification OAuth2, endpoint OSLC du produit réel, API REST compatible avec le produit choisi, données complètes du modèle, gestion des autorisations, synchronisation bidirectionnelle, collisions de versions et persistance distante. La présence d'identifiants dans l'interface ne déclenche pas encore de connexion technique.

**Effort estime : élevé.**

### Point d'amélioration 4 : Extraction depuis des cahiers des charges au format PDF

Jusqu'à présent, les tests ont été menés uniquement avec des cahiers des charges sous forme textuelle. L'objectif est d'intégrer et d'éprouver l'extraction depuis des fichiers PDF, notamment ceux contenant des tableaux et des images, afin de vérifier la capacité du système à récupérer l'intégralité des informations utiles.

**Etat dans le code :** le dépôt contient bien `extract_pdf_spans()` dans `pdf_extractor.py`, avec tests pour les positions, pages, ligatures et rotations. `/api/run-pipeline` et `/api/chat` acceptent des fichiers PDF encodés en base64. L'extraction récupère seulement les blocs textuels via PyMuPDF. Aucun OCR d'image ni lecture fiable des tableaux n'est visible dans le code principal. `test_cahier_recette_in05.py` couvre les fichiers illisibles, mais pas des PDF métier avec tableaux et images.

**Effort estime : élevé.**

**Ordre de priorité réaliste pour les semaines restantes :**

1. Corriger la vue Action Flow et ajouter le filtre de texte avant PDF.
2. Completer les tests PDF sur tableaux, images et mise en page complexe.
3. Completer la visualisation et etudier une alternative deployable a SysON.
4. Construire une preuve de connexion PLM sur un environnement de test, puis ajouter l'authentification réelle.

## 9. Résumé pour la presentation

**5 messages clés**

1. SysmEasy transforme un besoin en texte ou PDF en modèle SysML v2, vues et rapport PDF.
2. La syntaxe est vérifiée par ANTLR4 et les nombres sont contrôlés pour éviter les inventions non justifiées.
3. Les calculs de masse, puissance, autonomie et couverture satisfy sont déterministes et testés.
4. Le système sait demander une clarification plutôt que deviner une donnée critique.
5. Les tests locaux actuels réussissent tous : 104 tests passent sur la branche observée.

**3 prochaines étapes**

1. Corriger la vue Action Flow et nettoyer le texte avant l'export PDF.
2. Tester réellement des PDF contenant tableaux, images et mise en page complexe.
3. Passer de l'export PLM demonstratif à une connexion de test authentifiée avec un endpoint réel.

## Points non vérifiés

- La disponibilité réelle de SysON sur Vercel n'a pas été confirmée dans le code.
- Aucun moteur Z3 actif n'est confirmé dans le pipeline observé.
- La liaison de production avec 3DEXPERIENCE ou Windchill n'est pas vérifiée.
- L'OCR des textes présents uniquement dans les images PDF n'est pas confirmé.
- La lecture fiable de toutes les tables PDF n'est pas confirmée.
- Le chemin complet entre tous les agents A1 à A7 n'est pas unique : plusieurs interfaces coexistent.

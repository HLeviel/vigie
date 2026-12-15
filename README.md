# Vigie

[![CI](https://github.com/HLeviel/vigie/actions/workflows/ci.yml/badge.svg)](https://github.com/HLeviel/vigie/actions/workflows/ci.yml)
[![Licence MIT](https://img.shields.io/github/license/HLeviel/vigie)](LICENSE)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2FHLeviel%2Fvigie%2Fmain%2Fpyproject.toml)](pyproject.toml)

**Un copilote IA de recherche d'emploi pour le marché français : il surveille les offres et ne signale que celles qui comptent.**

> **English summary.** Vigie is a job-search copilot for the French market, built as a portfolio project. It is a monorepo of four modules: `radar` (daily job collection from official APIs, no LLM), `match` (three-stage offer/CV scoring with a measured evaluation), `cv` (tailored CV and cover letter, written through OpenRouter with a deterministic source checker) and `agent` (a LangChain agent orchestrating the others, with human approval before any action). **Current status: the repository contains the design only; no module is implemented yet.**

## Origine du nom

Dans un navire, la vigie est le marin posté en haut du mât. Elle surveille l'horizon en continu et ne signale que ce qui mérite l'attention du pont. Le projet reprend ce principe : parcourir beaucoup d'offres, n'en remonter que quelques-unes.

## Le problème

Chercher un poste en France oblige à surveiller plusieurs sources (France Travail, APEC, LinkedIn, Welcome to the Jungle, pages carrières des entreprises), à écarter les doublons et les offres hors sujet, puis à adapter son CV à chaque candidature. Ce travail est répétitif et se fait à la main.

Ce qui distingue Vigie des projets existants :

- **France d'abord.** Les sources, les critères (région, télétravail, type de contrat) et la langue sont pensés pour le marché français.
- **Scoring hybride et évalué.** Règles éliminatoires, puis embeddings, puis LLM sur les meilleures offres seulement. La qualité est mesurée (precision@k sur un jeu d'offres annotées), pas supposée.
- **Déploiement serverless.** Collecte planifiée par GitHub Actions, puis migration vers AWS (Lambda, EventBridge, DynamoDB).

## Architecture

```mermaid
flowchart LR
    A1[API France Travail] --> C
    A2[API Adzuna] --> C
    A3[APIs publiques des ATS<br/>pages carrières] --> C
    A4[Alertes email<br/>APEC, LinkedIn, WTTJ] --> C
    A5[JobSpy<br/>optionnel, désactivé] -.-> C
    C[Collecte<br/>sans LLM] --> D[Dédoublonnage]
    D --> F[Filtres<br/>règles éliminatoires]
    F --> E[Similarité<br/>embeddings]
    E --> L[Score LLM<br/>meilleures offres seulement]
    L --> G[Digest]
    G --> H{{Validation humaine}}
    H --> CV[Adaptation CV<br/>et lettre]
```

La collecte, le dédoublonnage et les filtres appartiennent à `radar`. Les trois étages de score appartiennent à `match`. Le digest est la sortie quotidienne (il donne l'`uid` de chaque offre, à copier dans le workflow `cv-make.yml`) ; l'`agent` orchestre l'ensemble et demande une validation humaine avant toute action.

## Modules

Spécifications : module `radar` : [`docs/specs/radar.md`](docs/specs/radar.md) (version 1.8) ; module `match` : [`docs/specs/match.md`](docs/specs/match.md) (version 1.8) ; module `cv` : [`docs/specs/cv.md`](docs/specs/cv.md) (version 1.13).

| Module | Rôle | Statut |
|---|---|---|
| `radar` | Veille quotidienne des offres, sans LLM | Lots M1 et M2 implémentés ; exécution réelle vérifiée le 24/11/2026 (dépôt privé `vigie-run`, digest reçu, état S3 relu à l'exécution suivante). Alertes email : France Travail vérifié, APEC, WTTJ et LinkedIn non (#16). API France Travail : en attente d'accès (#19) |
| `match` | Score offre/profil en étages (règles, embeddings, LLM), évaluation precision@k | En cours : étapes 1 à 8 et 10 : profil (`profile.yaml` réduit aux attentes ; accroche et missions lues dans `cv.yaml` par le module commun `vigie.career`, une version par intitulé de mission, `profile_hash` couvrant aussi `cv_hash`), `vigie match check`, score hybride explicable, fournisseurs d'embeddings `local` et `bedrock`, intégré à `radar run` et au digest (tri par score, code de sortie 6), annotation (`vigie match label`, en interactif ou par fichier CSV dans un tableur, avec trois workflows pour `vigie-run`) et évaluation (`vigie match eval`, rapport Markdown + SVG). Commandes `vigie match score [--all] [--dry-run]` (compteurs seulement) et `vigie match explain UID` (privé : affiche l'offre) ; textes d'embeddings tronqués à la limite déclarée par chaque fournisseur. Jamais exécuté pour de vrai : aucune offre réelle n'est encore annotée, donc aucun rapport réel ; fournisseurs testés avec des doubles. L'étage LLM (réévaluation des meilleures offres via OpenRouter, modèle choisi par la configuration) est écrit et testé avec un faux serveur mais **n'a jamais été exécuté contre le vrai service** et n'est pas évalué : il reste désactivé tant que `hybrid+llm` n'a pas prouvé un gain |
| `cv` | CV de deux pages et lettre adaptés, avec garde-fou de source | Étapes 1 à 10 livrées (lots C1 à C4), étapes 7 quater (a) et (b) et 7 quinquies livrées [spec](docs/specs/cv.md) 1.11 : CV de référence `cv.yaml` (parcours `career`, accomplissements rattachés à un emploi, groupes de compétences ; schéma strict, empreinte `cv_hash`, exemple fictif) et `vigie cv check` (plus de comparaison avec `profile.yaml` : `cv.yaml` est la source unique du parcours, #76). Schéma du brouillon de CV et `vigie cv schema` (export JSON Schema). Vérificateur déterministe et `vigie cv verify` (chiffres, compétences, entités, années et durées, mises en gras, présentation, `gaps`, longueur, mise en page par composition Typst en mémoire ; code 6 si rejets, 7 si la composition échoue). Gabarit Typst, CV complet (`vigie cv full`) et mesure des accomplissements en points, lignes pour l'affichage, et budget de la page 2 (`vigie cv lines`), contrôle de la page 1 dans `check`. Rendu d'un brouillon en deux pages, PDF et Markdown (`vigie cv render` : section « Expériences clés », gras, ordre chronologique imposé, contrôle de mise en page, échec fermé : texte source à la place d'une reformulation rejetée, lettre filtrée, accomplissements retirés si la page 2 déborde ; code 6 si une substitution a eu lieu). Contexte d'une offre (`vigie cv context`), pertinence des accomplissements (embeddings de `match`, recouvrement des compétences), sélection de base en points avec section clé, `vigie cv make --no-llm` (CV produit sans LLM, textes sources) et table `cv_runs` (compteurs seulement). Dates non renseignées (`1970-01`, `1970`) : affichées « jusqu'en mars 2025 » (début non renseigné) ou sans année, jamais transmises au LLM, comptées par `vigie cv check`. Section facultative `experience` (lignes de synthèse en page 1, après l'accroche, recopiées telles quelles ; l'ancienne section « Expérience » du parcours devient « Parcours »). En-tête : tous les liens de `identity.links` affichés dans l'ordre saisi, en forme courte (sans `https://` ni `www.`) avec l'URL complète pour cible cliquable, retour à la ligne entre deux éléments jamais dans un lien. Rédaction par LLM (OpenRouter, `cv.llm.enabled`, prompt `cv_v5`) : `vigie cv draft` (brouillon seul) et `vigie cv make` (brouillon, boucle d'outil, rendu en échec fermé ; jetons dans `rapport.json` et `cv_runs`) ; offre transmise comme donnée délimitée, `gaps` tirés de `match` ; pas de repli silencieux si le LLM est indisponible (code 1, `--no-llm` possible). Lettre de motivation (`letter_v1` : trois paragraphes, 250 mots au plus, formules creuses interdites, chaque paragraphe vérifié et supprimé s'il est rejeté ; nom, coordonnées, date, objet et formules d'appel posés par le gabarit, jamais par le LLM) : `lettre-<entreprise>-<date>.pdf` et `.md`, `--letter/--no-letter` ; workflow `cv-make.yml` pour `vigie-run` (modèle fourni dans `examples/vigie-run`). Le contrôle LLM optionnel (`cv.verify.llm_check`) n'est pas implémenté : l'option est acceptée avec un avertissement (#62). Le Digest affiche l'`uid` de chaque offre. Étape 7 bis (a) : épingles `pin` (accomplissements, formations, certifications : toujours présents dans tout CV produit, jamais retirés par l'échec fermé, condensables pour les accomplissements ; `check` refuse un `cv.yaml` dont les épinglés ne tiennent pas seuls en page 2) et section `activities` (une ligne en fin de page 2, place déduite du budget avant toute sélection, jamais transmise au LLM). Étape 7 bis (b) : modèles de la page 1 rédigés par le LLM (titre, accroche, 1 à `cv.experience_max` lignes d'expérience de 25 mots au plus, sources citées parmi les modèles, accomplissements et emplois), formation et certifications choisies par `id` (épinglées toujours présentes), condensation libre d'un accomplissement (une seule source, jamais plus longue qu'elle) ; échec fermé de la page 1 : lignes générées remplacées par les modèles, puis formations et certifications non épinglées retirées. Étape 7 ter : un accomplissement a un `summary` (`summary_en`) et des `bullets` (`id`, `text`, `text_en`, sans compétences) ; `text` et `text_en` sont renommés, `cv check` refuse l'ancienne forme ; mesure par partie (titre, résumé, puces) en points, additive ; le LLM reçoit **tous** les accomplissements avec toutes leurs puces et choisit celles à garder (de 0 à toutes), le vérificateur contrôle résumé et puces (puce d'un autre accomplissement ou en double rejetée, condensation d'une puce limitée à sa source), l'échec fermé remplace une condensation rejetée par la source ; présentation « Titre / Client (dates) ». Étape 7 bis (c) : boucle d'outil à la place de la boucle de correction (`cv_v5`) : le LLM reçoit deux outils, `verifier_brouillon` (rejets sans texte, lignes en trop, place libre, lignes mesurées) et `soumettre_brouillon`, avec `tool_choice: required` ; `cv.llm.max_tool_calls` (4) et `cv.llm.max_total_tokens` (40 000) remplacent `max_repairs` ; sans soumission, meilleur brouillon vérifié, sinon sélection sans LLM ; un modèle sans appel d'outils est refusé avec un message nommant les paramètres ; le rapport donne vérifications, jetons et coût (si le serveur le fournit). Étape 9 : `vigie cv eval` (jeu fictif du paquet : CV d'exemple et 12 offres, dont 3 adverses ; variantes `no-llm` et `cli:<modèle>` pour chaque modèle de `cv.evaluation.models` ; fidélité, couverture, pertinence de la page 2, résistance aux offres adverses, coût ; rapport Markdown sans texte, code 6 si un critère bloquant n'est pas respecté), premier rapport dans `docs/eval/` ; `cv.llm.max_tokens` passe à 8000 par défaut, une réponse coupée reste une erreur. Étape 10 (C4, facultatif) : `vigie cv import CV.pdf --output cv.draft.yaml` (texte extrait par `pypdf`, envoyé comme donnée délimitée au LLM de `cv.llm`, prompt `import_v1` ; le code attribue les `id`, valide avec le schéma du CV de référence et renvoie les erreurs au LLM pour correction ; brouillon marqué `# À relire`, jamais d'écrasement d'un fichier existant, aucune sortie de texte du CV ; relecture humaine obligatoire). Étape 7 quater (a) : dates affichées « janv. 2024 à mars 2025 » (« jusqu'en mars 2025 » si le début est inconnu) ; thème du gabarit livré dans `cv.theme` (police, taille, couleur d'accent, marges, espacements, titres de section) et `cv.fonts_dir` (polices ajoutées, système ignoré), passés au gabarit en JSON, vérifiés par la CLI (police introuvable : erreur, pas de repli) et inclus dans l'empreinte du gabarit qui sert de clé au cache de mesure. Étape 7 quater (b) : gabarit complet (`cv.template`, `cv.letter_template`, chemins `.typ`), contrat 1 documenté dans [`docs/cv-template.md`](docs/cv-template.md) (déclaration de version, données en JSON, quatre modes, marques `<m>`), `vigie cv template --output DIR` (copie des gabarits de référence et rappel du contrat, sans écraser), contrôles de `vigie cv check` (compilation sur un CV fictif puis sur le vrai CV dans les quatre modes ; gabarit non conforme refusé, sans repli ; racine Typst limitée au dossier du gabarit ; texte du PDF vide ou désordonné signalé). Étape 7 quinquies : intitulés multiples par accomplissement : `title` (par défaut), `title_en` facultatif et `alt_titles` facultatif (liste de `{ id, text, text_en }`, `id` uniques dans tout le fichier, préfixés par l'`id` de l'accomplissement par usage), choisis par `id` par le LLM selon l'offre (champ `title` du brouillon : `null`, l'`id` de l'accomplissement ou celui d'un de ses intitulés alternatifs), jamais écrits par lui ; **chaque intitulé doit être vrai**, ce sont des façons différentes de nommer le même accomplissement ; ligne de titre mesurée pour chaque intitulé, contrôle « Intitulés » du vérificateur, tous les intitulés comptent comme faits de l'accomplissement, intitulé rejeté remplacé par le défaut, prompt `cv_v5` ; sans LLM, CV complet et `vigie cv lines`, l'intitulé par défaut s'applique ; `vigie cv import` ne produit que l'intitulé par défaut. **Pertinence par Jev, page 2 choisie par le code** (spec cv 1.12, étape 7 septies b) : un appel de l'API Decisions d'OpenRouter (alpha, `data_collection: deny` envoyé) par accomplissement, une question par version d'intitulé et par puce (`prompts/relevance_v1.yaml`, `noul` ou `score`), valeurs en cache (table `relevance`, migration 8 de `radar.db` : une base migrée est refusée par les versions antérieures), version datée du modèle enregistrée, question non répondue = 0 et comptée à part, jamais de repli silencieux sur les embeddings (`cv.relevance.provider: embeddings` reste une variante) ; sélection de la page 2 par sac à dos exact en demi-points (épingles d'abord, égalité vers le plus récent), puces par pertinence, intitulé le plus pertinent, remplissage, section clé ; le LLM (prompt `cv_v6`, `max_tokens` 4000) ne rédige plus que la page 1 ; `cv.weights` devient `cv.relevance.weights`. **Évaluation de la pertinence** (spec cv 1.12 §12, étape 7 septies c) : vérité de terrain écrite à la main dans le jeu fictif (`expected`, `expected_titles`, une ligne de justification par offre) ; variantes `select:embeddings`, `select:jev:noul:<modèle>` et `select:jev:score:<modèle>` (`cv.evaluation.relevance`, plus celle de `cv.relevance`) ; rappel, précision, rappel au rang k, intitulés attendus, saturation de Noul (> 0,95), appels et coût de la pertinence ; une ligne de progression par offre et par variante et rapport réécrit après chaque variante. |
| `agent` | Agent LangChain, validation humaine avant action | Prévu |

Seul `radar` est implémenté ; `match`, `cv` et `agent` sont prévus. Le détail de ce qui est vérifié ou non est dans la [spécification](docs/specs/radar.md) et dans les issues étiquetées `à-vérifier`.

## Démarrage rapide

> **En cours.** Seul `radar` est partiellement utilisable (collecte Adzuna, stockage, filtres). `match` n'a pour l'instant que son profil et la commande `vigie match check` (pas encore de score) ; `cv` et `agent` n'existent pas.

```bash
git clone https://github.com/HLeviel/vigie.git
cd vigie
uv sync
cp .env.example .env
```

Variables d'environnement (voir [`.env.example`](.env.example)) :

| Variable | Usage |
|---|---|
| `FT_CLIENT_ID`, `FT_CLIENT_SECRET`, `FT_SCOPE` (facultatif) | API France Travail |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | API Adzuna (lot M2) |
| `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD`, `IMAP_FOLDER` | Lecture des alertes email, en lecture seule (mot de passe d'application) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `DIGEST_TO` | Envoi du digest (lot M2) |
| `VIGIE_STATE_BUCKET` | Bucket S3 privé de l'état (lot M2) |

Les secrets sont lus uniquement par `src/vigie/settings.py`. Le squelette de ce chargement existe ; le reste de `radar` reste à écrire.

Lancement de `radar` (voir `config/radar.example.yaml` pour la configuration) :

```bash
uv run vigie radar check --config config/radar.yaml
uv run vigie radar run --config config/radar.yaml --dry-run
uv run vigie radar stats
uv run vigie radar digest --config config/radar.yaml   # écrit digest.html (ou .md), jamais sur la console
uv run vigie radar collect --config config/radar.yaml  # collecte seule (puis `match score`, `notify`)
uv run vigie radar notify --config config/radar.yaml   # descriptions fournies, digest, envoi, marquage
uv run vigie radar export --output offres.jsonl        # offres nouvelles sans description complète
```

`check` ne fait aucun appel réseau. `run --dry-run` collecte sans rien écrire. `digest` écrit les nouveautés dans un fichier privé (mode 0600, ignoré par git). `run` envoie aussi le digest par email si les variables SMTP sont définies (`--no-email` pour l'éviter), et synchronise l'état avec S3 si `VIGIE_STATE_BUCKET` l'est. `run` équivaut à `collect`, chargement des descriptions fournies, scoring (`match`) et `notify`, dans un seul processus. Une **description complète fournie** (`offres/<clé>.md`, déposée par l'utilisateur dans le stockage privé ou, en local, dans le dossier de `--descriptions`) remplace l'extrait de la source dans `match` et `cv` ; le digest indique la clé du fichier à créer. Vigie ne va jamais chercher la page d'origine d'une offre.

## Exécution planifiée : code public, exécution privée

Ce dépôt est **public** : il contient le code, les tests, la CI et des données **fictives**, et il n'a **aucun secret**. L'exécution réelle (vrais critères, vraies entreprises ciblées, CV, secrets, état, logs) a lieu dans un dépôt **privé** `vigie-run`, qui ne contient pas de code Python : son workflow installe une **version taguée** de Vigie (`uv tool install "git+https://github.com/HLeviel/vigie@vX.Y.Z"`, jamais `main`) puis lance `vigie radar run`, qui collecte, envoie le digest par email et synchronise l'état avec un bucket S3 privé. Authentification AWS par OIDC : aucune clé stockée.

- Modèle du dépôt privé, pas à pas (bucket S3, rôle IAM, environnement GitHub `radar`, secrets) : [`examples/vigie-run/`](examples/vigie-run/README.md).
- Publier une version : mettre à jour `version` dans `pyproject.toml`, puis pousser un tag `vX.Y.Z` ; [`release.yml`](.github/workflows/release.yml) relance la CI, vérifie que le tag correspond à la version du paquet, puis crée la release avec son journal des changements.
- Sécurité et fuite de secret : [`SECURITY.md`](SECURITY.md).

Codes de sortie de `run` : `0` succès, `1` erreur de configuration ou de secrets, `2` toutes les sources ont échoué, `3` au moins une source a échoué, `4` envoi du digest échoué, `5` état S3 inaccessible ou non synchronisé.

## Choix techniques

- **APIs officielles plutôt que scraping.** Stables, autorisées, sans risque de blocage ni de non-conformité aux conditions d'utilisation. JobSpy n'est qu'une option, désactivée par défaut.
- **Pas de LLM à la collecte.** La collecte est déterministe, peu coûteuse et reproductible. Le LLM n'intervient qu'en fin de chaîne, sur un petit nombre d'offres.
- **État stocké hors du cache GitHub Actions.** Le cache peut être évincé ; l'historique des offres vues ne doit pas l'être. L'état vit dans un bucket S3 privé (base SQLite, écriture conditionnelle).
- **Annonces traitées comme entrée potentiellement malveillante.** Le texte d'une offre est une donnée non fiable : il est nettoyé et délimité avant d'atteindre le LLM, pour limiter les injections de prompt.
- **Garde-fou sur le CV.** Aucune ligne générée sans source dans le CV de référence.

## Données personnelles

Le dépôt public utilise uniquement un **profil fictif**. Le vrai CV et les digests restent privés et ne sont jamais committés.

**Étage LLM (optionnel, désactivé par défaut)** : quand il est activé dans `vigie-run`, une version nettoyée du profil (sans noms d'entreprise ni dates) et le texte des offres évaluées transitent par **OpenRouter** puis par le fournisseur du modèle choisi. Il en va de même si tu choisis OpenRouter pour les **embeddings** (texte du profil et des offres plongés). Chaque requête demande `data_collection: "deny"` ; vérifie aussi les réglages de confidentialité de ton compte OpenRouter et la politique du fournisseur avant activation.

## Compétences mises en œuvre

Python, GitHub Actions, AWS (Lambda, EventBridge, DynamoDB), RAG, embeddings, agents LangChain, Claude Code, Agent Skills, GitHub Copilot.

Ces compétences sont l'objectif du projet ; elles seront démontrées module par module au fil de l'implémentation.

## Feuille de route

1. `radar` : collecte France Travail et Adzuna, dédoublonnage, GitHub Actions.
2. `radar` : ATS publics, alertes email, puis AWS (Lambda, EventBridge, DynamoDB).
3. `match` : filtres, embeddings, score LLM, jeu annoté et precision@k.
4. `cv` : CV et lettre adaptés avec garde-fou de source.
5. `agent` : orchestration LangChain avec validation humaine.

## Licence

[MIT](LICENSE).

## Auteur

Hubert Leviel, [@HLeviel](https://github.com/HLeviel).

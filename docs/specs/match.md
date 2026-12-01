# Spécification : module `vigie/match`

> Version 1.4, 1er décembre 2026 (voir le journal des modifications). Document destiné à l'implémentation par Claude Code. Emplacement : `docs/specs/match.md`.
> Prérequis : `docs/specs/radar.md` (1.5). Les règles transverses de `radar` s'appliquent ici sauf mention contraire : secrets (section 7), confidentialité, fixtures fictives, décisions hors spec (section 18).
> En cas d'ambiguïté, ou si un modèle ou une API ne se comporte pas comme décrit, **s'arrêter et poser la question** plutôt que deviner.

## 1. Objectif

`match` attribue à chaque offre retenue par `radar` un **score d'adéquation** avec le profil de l'utilisateur, **explique** ce score (compétences trouvées, compétences manquantes, points de vigilance) et permet au digest de présenter les offres **de la plus pertinente à la moins pertinente**.

Le module a un second objectif, propre au portfolio : **mesurer** la qualité du classement. Chaque étage du scoring (règles, embeddings, LLM) doit prouver, chiffres à l'appui, qu'il améliore le classement par rapport à l'étage précédent.

Principes :
- **Scoring en étages, du moins cher au plus cher** : règles, puis embeddings, puis LLM sur les meilleures offres seulement.
- **Pas d'étage sans mesure** : un étage n'est activé par défaut que si l'évaluation montre un gain.
- **Explicable** : chaque score est accompagné de ses raisons, stockées et affichées.
- **Le texte des offres est une entrée non fiable** : il ne doit jamais pouvoir modifier le comportement du LLM.
- **Le profil et les offres réelles restent privés** : seules des données fictives et des **métriques agrégées** sont publiées.

## 2. Périmètre

| Lot | Contenu |
|---|---|
| M1 | Profil structuré, embeddings (deux fournisseurs), score hybride explicable, stockage, CLI, intégration au digest |
| M2 | Évaluation : annotation, jeu de données privé, métriques, comparaison des variantes, rapport publiable |
| M3 | Étage LLM : réévaluation des meilleures offres avec explication structurée, protégée contre l'injection, mesurée par l'évaluation de M2 |

Hors périmètre :
- Dédoublonnage sémantique des offres (piste pour plus tard, réutilisera les embeddings).
- Génération de CV ou de lettre (module `cv`).
- Récupération de la description complète d'une offre sur le site d'origine : interdite (section « Exclus » de `radar`). `match` travaille avec le texte que `radar` a stocké, même partiel.

## 3. Profil

### Fichier `profile.yaml`
Source unique du profil, réutilisée plus tard par le module `cv`. Le vrai fichier vit **uniquement dans `vigie-run`** (`profile/profile.yaml`) ; le dépôt public contient `config/profile.example.yaml`, **entièrement fictif**.

```yaml
summary: >                      # 3 à 6 lignes : positionnement, années d'expérience, domaines
  Ingénieur data et IA, 10 ans d'expérience...
target_roles: ["AI engineer", "ML engineer", "data engineer"]

skills:
  must_have: [python, rag, aws]          # compétences maîtrisées et revendiquées
  nice_to_have: [langchain, embeddings]  # en cours d'acquisition
  avoid: [sap, cobol]                    # technologies non souhaitées

experiences:                    # du plus récent au plus ancien
  - title: "Co-fondateur, CTO"
    company: "Exemple SAS"
    start: 2021-01
    end: null                   # null = en cours
    description: >
      Plateforme de mise en relation par vidéo et IA...
    skills: [python, aws, rag]

preferences:
  remote: [FULL, PARTIAL]       # valeurs de Offer.remote acceptées
  contract_types: [CDI, FREELANCE]
  min_salary: 55000             # annuel brut en euros ; ignoré si l'offre n'a pas de salaire
  languages: [fr, en]
```
- Schéma strict (pydantic, `extra=forbid`) ; mêmes règles d'erreur que la configuration de `radar` (jamais la valeur saisie dans un message).
- Compétences normalisées (minuscules, sans accents) ; une table de **synonymes** versionnée dans le code (`ml` = `machine learning`, `llm` = `large language model`, `aws` = `amazon web services`…) sert à la correspondance lexicale.
- `profile_hash` = SHA-256 du contenu normalisé : il identifie la version du profil utilisée pour un score. Un changement de profil invalide les scores et les embeddings du profil, pas ceux des offres.

### Option PDF
Non incluse en M1 : le profil se saisit en YAML. L'extraction d'un CV PDF vers `profile.yaml` est une piste du module `cv`.

## 4. Scoring

### Vue d'ensemble
```
offre retenue par radar
  → étage 0 : préférences (éliminatoires ou pénalités)
  → étage 1 : score hybride = sémantique (embeddings) + lexical (compétences)
  → étage 2 (M3) : LLM sur les N meilleures offres
  → score final 0-100 + raisons
```

### Étage 0 : préférences
Appliqué aux offres non filtrées par `radar`. Chaque règle donne soit une exclusion (score 0, raison stockée), soit une pénalité configurable :
- contrat connu absent de `preferences.contract_types` : exclusion ;
- télétravail connu absent de `preferences.remote` : pénalité (`UNKNOWN` jamais pénalisé) ;
- salaire maximum connu inférieur à `min_salary` : pénalité (salaire inconnu jamais pénalisé) ;
- compétence de `skills.avoid` dans le titre : pénalité.
Raisons stockées sous forme de codes : `pref:contract`, `pref:remote`, `pref:salary`, `pref:avoid:<compétence>`.

### Étage 1 : score hybride
- **Texte de l'offre** pour les embeddings : `titre + entreprise + description`, nettoyé (caractères invisibles retirés, espaces normalisés), tronqué à la limite du modèle. La longueur de la description est conservée comme indicateur de **confiance**.
- **Textes du profil** : `summary`, chaque expérience (titre + description + compétences), et une ligne par rôle cible. Chacun a son embedding.
- **Score sémantique** : similarité cosinus entre l'offre et chaque texte du profil ; score = moyenne des `k` meilleures similarités (`k` = 3 par défaut), ramenée sur 0-100 par une normalisation **fixée sur le jeu d'évaluation** (pas de normalisation par lot, pour que le score d'une offre ne dépende pas des autres offres du jour).
- **Score lexical** : couverture des compétences du profil retrouvées dans l'offre (mots entiers, synonymes compris), pondérée `must_have` > `nice_to_have`.
- **Score hybride** = `w_sem × sémantique + w_lex × lexical − pénalités`, borné à 0-100. Poids par défaut fixés après l'évaluation (M2) ; valeurs initiales : `w_sem = 0,7`, `w_lex = 0,3`.
- **Explication** : compétences trouvées, compétences `must_have` absentes, texte du profil le plus proche, pénalités appliquées, niveau de confiance (`faible` si la description fait moins de 300 caractères).

### Étage 2 : LLM (M3)
- Uniquement sur les `N` offres au meilleur score hybride de l'exécution (`N` = 10 par défaut) et dont la confiance n'est pas `faible`.
- Sortie **structurée et validée** (schéma pydantic) : `score` (0-100), `recommendation` (`postuler`, `à voir`, `passer`), `strengths` (3 au plus), `gaps` (3 au plus), `risks` (3 au plus), chacun en une phrase.
- Une réponse invalide est rejetée (une nouvelle tentative au plus) ; l'offre garde alors son score hybride.
- Score final = score LLM si disponible, sinon score hybride. Les deux sont stockés.
- Cache : pas de nouvel appel si l'offre, le profil (`profile_hash`), le modèle et la version du prompt n'ont pas changé.
- Budget : nombre maximal d'appels et de jetons par exécution, configurable ; au-delà, l'étage s'arrête proprement et le signale dans le rapport d'exécution.

### Protection contre l'injection (M3)
- Le prompt système contient seules les instructions ; le profil et l'offre sont passés comme **données**, dans des balises délimitées, avec la consigne explicite de ne suivre aucune instruction qu'elles contiendraient.
- Aucun outil, aucune navigation, aucune URL suivie : le LLM ne peut que répondre au schéma.
- Une offre `suspicious` (champ de `radar`) n'est **pas** envoyée au LLM : elle garde son score hybride, avec le marqueur `suspicious`.
- Le texte de l'offre est nettoyé avant envoi (caractères invisibles et bidirectionnels retirés, longueur bornée).
- Tests avec des offres hostiles (fixture `linkedin_hostile.eml` de `radar` et cas dédiés) : la sortie doit rester conforme au schéma et le score ne doit pas être imposé par le texte de l'offre.

## 5. Fournisseurs

Interfaces communes, un fichier par fournisseur, enregistrées dans un registre (même principe que les sources de `radar`) :
```python
class Embedder(Protocol):
    name: str  # ex. "local:<modèle>", "bedrock:<modèle>@<dim>", "openrouter:<modèle>@<dim>"
    dim: int

    def embed(self, texts: list[str], kind: Literal["query", "document"]) -> list[list[float]]: ...


class Judge(Protocol):  # M3
    name: str

    def assess(self, profile: Profile, offer: OfferView) -> Assessment: ...
```
- `kind` permet les préfixes ou modes propres à certains modèles (requête / document).
- Les vecteurs sont normalisés (norme 1) avant stockage.

### Embeddings (M1) : trois fournisseurs, pour pouvoir les comparer
| Fournisseur | Exécution | Candidats à évaluer (disponibilité et noms exacts à vérifier) |
|---|---|---|
| `local` | `sentence-transformers` sur CPU, dépendance optionnelle `vigie[local]` | modèles multilingues (français et anglais) de la famille E5 ou BGE, taille small ou base |
| `bedrock` | AWS Bedrock, authentification OIDC existante | **Cohere Embed v4** uniquement (détail ci-dessous) |
| `openrouter` | API d'embeddings d'OpenRouter, même clé que l'étage LLM | **Cohere Embed 5 Pro** (`cohere/embed-5-pro`) ; tout autre modèle d'embedding d'OpenRouter par simple configuration |

- Le modèle par défaut est choisi **par l'évaluation** (M2) ; tant qu'elle n'est pas faite, aucun défaut n'est imposé : le modèle est obligatoire dans la configuration.
- `local` : modèle téléchargé une fois et mis en cache ; dans `vigie-run`, le cache Actions est acceptable ici (un modèle se retélécharge sans perte de données).
- `bedrock` : le rôle IAM de `vigie-run` reçoit `bedrock:InvokeModel` sur les **seuls ARN des modèles utilisés** (détail ci-dessous).

#### Bedrock : Cohere Embed v4
Amazon Titan Text Embeddings V2 et Cohere Embed Multilingual v3 ne sont plus proposés dans la région utilisée (`us-west-1`) : leur prise en charge est **retirée du code**. Le fournisseur `bedrock` ne gère plus qu'une famille, **Cohere Embed v4** (multilingue, contexte de 128 000 jetons).
- **Identifiant** : toujours lu dans `match.embeddings.model`, jamais écrit dans le code. Le code reconnaît la famille par le suffixe `cohere.embed-v4`, avec ou sans préfixe de profil d'inférence (`us.`, `eu.`, `global.`) ; tout autre modèle est refusé par `vigie match check` avec un message qui cite les formes acceptées.
- **Profil d'inférence obligatoire hors de quelques régions** : Embed v4 n'est appelable directement (`cohere.embed-v4:0`) que dans peu de régions (`us-east-1`, `eu-west-1`, `ap-northeast-1` d'après la documentation AWS). Depuis `us-west-1`, il faut le profil géographique `us.cohere.embed-v4:0`, qui répartit les appels entre `us-east-1`, `us-east-2`, `us-west-1` et `us-west-2`.
- **Région** : nouveau champ optionnel `embeddings.region` ; s'il est absent, région de la session AWS (celle du workflow). Il permet d'appeler Bedrock dans une autre région que le bucket S3.
- **Requête** (`InvokeModel`) : `texts`, `input_type` = `search_query` si `kind` vaut `query`, `search_document` sinon, `embedding_types: ["float"]`, `output_dimension` = `embeddings.dimensions`.
- **Dimension** : champ optionnel `embeddings.dimensions`, valeurs acceptées 256, 512, 1024 ou 1536 ; défaut 1536 (défaut du modèle). L'évaluation peut comparer deux dimensions.
- **Réponse** : la documentation montre deux formes, `embeddings: {"float": [[…]]}` et `embeddings: [[…]]`. Le code accepte les deux et refuse tout le reste ; il vérifie que le nombre de vecteurs égale le nombre de textes et que chaque vecteur a la dimension demandée.
- **Lots** : 96 textes au plus par appel (limite de Cohere, à confirmer sur Bedrock ; en cas d'écart, s'arrêter et demander).
- **Nom de l'embedder** : `bedrock:<modèle>@<dimension>`. Changer de modèle ou de dimension change le nom : les offres et le profil sont réencodés, les anciens vecteurs restent en base. Les rapports d'évaluation déjà publiés avec Titan ou Cohere v3 restent tels quels, avec leur nom de modèle.
- **IAM avec un profil d'inférence** : `bedrock:InvokeModel` sur l'ARN du profil (`arn:aws:bedrock:<REGION>:<COMPTE>:inference-profile/us.cohere.embed-v4:0`) **et** sur l'ARN du modèle de fondation dans chaque région de destination (`arn:aws:bedrock:<REGION_DESTINATION>::foundation-model/cohere.embed-v4:0`). Sans profil (appel direct dans une région qui le permet), le seul ARN du modèle suffit.
- **Accès au modèle** : Embed v4 est un modèle tiers facturé via AWS Marketplace. Son activation se fait une fois, depuis la console, par un utilisateur administrateur ; le rôle de `vigie-run` ne reçoit aucune permission Marketplace.
- **Localisation des données** : avec le profil `us.`, le profil et les offres sont traités dans des régions américaines. Pour les garder en Europe, utiliser `eu-west-1` avec `cohere.embed-v4:0`, ou une région européenne avec `eu.cohere.embed-v4:0`. Le README de `examples/vigie-run/` le signale ; le choix reste dans la configuration de `vigie-run`.

#### OpenRouter : Cohere Embed 5 Pro
Comparaison voulue : **Cohere Embed v4 via Bedrock contre Cohere Embed 5 Pro via OpenRouter, tous deux en 1536 dimensions**, pour que seul le modèle (et son fournisseur) diffère.
- **Appel** : `POST https://openrouter.ai/api/v1/embeddings` (format compatible OpenAI) avec le client OpenRouter de l'étage LLM (même secret `OPENROUTER_API_KEY`, mêmes timeouts et retries, en-tête `Authorization` masqué). Corps : `model`, `input` (liste de textes), `dimensions`, `encoding_format: "float"`.
- **Modèle** : lu dans `embeddings.model` (forme `fournisseur/modèle`), jamais écrit dans le code. Contrairement à Bedrock, aucune famille n'est imposée : tout modèle d'embedding d'OpenRouter est accepté, et `vigie match check` vérifie seulement la forme de l'identifiant.
- **Dimension** : `embeddings.dimensions`, **obligatoire** pour ce fournisseur (pas de défaut implicite, les modèles n'ont pas tous le même). Embed 5 Pro accepte de 256 à 2048 d'après la fiche OpenRouter ; la valeur retenue pour la comparaison est 1536. Le code vérifie que chaque vecteur reçu a la dimension demandée et refuse sinon.
- **Requête ou document** : Embed 5 distingue `search_query` et `search_document` (`search_document` par défaut). Vérifier dans la référence de l'API d'OpenRouter si ce paramètre peut être transmis. S'il peut l'être, l'envoyer selon `kind` comme pour Bedrock ; sinon, **s'arrêter et demander** avant d'implémenter (la comparaison avec Bedrock, qui l'utilise, serait biaisée).
- **Confidentialité** : envoyer `provider.data_collection: "deny"` si l'API d'embeddings accepte l'objet `provider` (à vérifier dans la référence ; sinon le signaler dans la PR). Le README précise que les offres et le profil transitent par OpenRouter puis par Cohere, et qu'Embed 5 Pro n'est pas disponible avec le routage européen d'OpenRouter.
- **Lots** : 96 textes au plus par appel par défaut, sauf limite documentée différente.
- **Coût** : jetons renvoyés par l'API enregistrés par appel et totalisés dans le rapport d'exécution, comme pour l'étage LLM.
- **Nom de l'embedder** : `openrouter:<modèle>@<dimension>`.

### LLM (M3) : OpenRouter
Un seul fournisseur, **OpenRouter**, pour pouvoir **changer de modèle par simple configuration**, sans modifier le code (une seule clé d'API pour tous les modèles). L'interface `Judge` reste générique : un autre fournisseur pourra s'ajouter plus tard.
- Appel : `POST https://openrouter.ai/api/v1/chat/completions` (format compatible OpenAI), clé dans le secret `OPENROUTER_API_KEY`, client HTTP commun de `radar` (timeouts, retries, en-tête `Authorization` masqué).
- **Modèle** : identifiant OpenRouter libre dans la configuration (forme `fournisseur/modèle`). Aucun identifiant de modèle n'est écrit dans le code ; `vigie match check` refuse une configuration LLM activée sans modèle.
- **Modèle retenu** dans `vigie-run` : **Mistral Large 4** (`mistralai/mistral-large-4-0`), qui prend en charge les sorties structurées par schéma JSON. Ce choix vit dans la configuration de `vigie-run` et dans les exemples de `examples/vigie-run/`, jamais dans le code. `config/radar.example.yaml` peut le citer comme exemple.
- **Sortie structurée** : `response_format` de type `json_schema` en mode strict, schéma généré depuis le modèle pydantic de `Assessment`, et `provider.require_parameters: true` pour que la requête ne parte que vers un fournisseur qui respecte le schéma. Si le modèle choisi ne le permet pas, OpenRouter renvoie une erreur : l'étage LLM est alors ignoré pour l'exécution (score hybride conservé), avec un message clair qui nomme le paramètre en cause, jamais l'offre.
- **Confidentialité** : `provider.data_collection: "deny"` dans chaque requête, pour exclure les fournisseurs qui conservent ou réutilisent les données. Vérifier aussi les réglages de confidentialité du compte OpenRouter avant activation. Le README signale que le profil et les offres envoyés au LLM transitent par OpenRouter puis par le fournisseur du modèle.
- **Coût** : `max_tokens` fixé par la configuration ; l'usage renvoyé par l'API (jetons d'entrée et de sortie) est enregistré par appel et totalisé dans le rapport d'exécution (compteurs seulement). Le budget de la section 4 s'applique.
- Température 0 par défaut ; prompt versionné dans le dépôt public (sans donnée personnelle).
- **Changer de modèle** : modifier `match.llm.model` dans la configuration de `vigie-run`. Le cache (section 4) inclut l'identifiant du modèle : les offres sont réévaluées avec le nouveau modèle, les anciens scores restent en base pour comparaison.

## 6. Configuration

Section `match` ajoutée à `config/radar.yaml` (même fichier, même schéma strict) :
```yaml
match:
  enabled: true
  profile: profile/profile.yaml
  embeddings:
    provider: bedrock          # local, bedrock ou openrouter
    model: "us.cohere.embed-v4:0"   # obligatoire tant que l'évaluation n'a pas fixé de défaut
    region: us-west-1          # bedrock seulement, optionnel : défaut = région de la session AWS
    dimensions: 1536           # bedrock : optionnel (256, 512, 1024, 1536) ; openrouter : obligatoire
  weights: { semantic: 0.7, lexical: 0.3 }
  penalties: { remote: 15, salary: 15, avoid: 20 }
  top_k_profile: 3
  llm:                         # M3
    enabled: false
    provider: openrouter
    model: "mistralai/mistral-large-4-0"   # identifiant OpenRouter, modifiable à tout moment
    temperature: 0
    max_tokens: 800            # par appel
    top_n: 10
    max_calls_per_run: 15
  digest:
    min_score: 40              # en dessous : offre comptée, pas listée
  evaluation:                  # M2 : candidats comparés par `vigie match eval`, en plus de `embeddings`
    candidates:
      - { provider: openrouter, model: "cohere/embed-5-pro", dimensions: 1536 }
    llm_models: []             # modèles OpenRouter comparés en plus de `llm.model`
```
- `region` est refusé pour un autre fournisseur que `bedrock` ; `dimensions` est refusé pour `local`.

### Secrets ajoutés
| Variable | Usage | Lot |
|---|---|---|
| `OPENROUTER_API_KEY` | étage LLM (OpenRouter) | M3 |

Les embeddings Bedrock n'ajoutent aucun secret (OIDC). Les embeddings OpenRouter réutilisent `OPENROUTER_API_KEY`. `settings.py` reste le seul lecteur des variables d'environnement ; `REQUIRED_BY_FEATURE` reçoit `llm_openrouter` et `embeddings_openrouter` (exigé si `embeddings.provider` ou un candidat d'évaluation vaut `openrouter`).

## 7. Stockage

Mêmes base (`radar.db`) et mécanisme de migrations que `radar` ; la base reste synchronisée avec S3 par `radar run`.

Tables ajoutées :
- `embeddings` : `owner` (`offer:<uid>` ou `profile:<hash>:<n>`), `model`, `text_hash`, `dim`, `vector` (BLOB float32), `created_at`. Clé : (`owner`, `model`, `text_hash`). Pas de recalcul si le texte n'a pas changé.
- `scores` : `uid`, `profile_hash`, `stage` (`hybrid` ou `llm`), `model`, `prompt_version`, `score`, `details` (JSON : raisons, compétences, confiance, sortie LLM validée), `created_at`.
- `labels` (M2) : `uid`, `label` (`pertinent`, `peut-être`, `non pertinent`), `labeled_at`, `profile_hash`.

Recherche par similarité : calcul en mémoire (NumPy) sur les offres de l'exécution ; volume attendu : quelques centaines d'offres par jour. Une extension vectorielle de SQLite n'est pas nécessaire en M1.

## 8. Intégration avec `radar`

- `vigie radar run` : quand `match.enabled` est vrai, l'étape de scoring s'insère **entre la collecte et le digest**. Elle ne s'applique qu'aux offres nouvelles, non filtrées, non notifiées.
- Une panne de `match` (fournisseur indisponible, quota, profil invalide) **ne bloque pas le digest** : les offres sont envoyées sans score, triées par date comme aujourd'hui, avec une mention dans le pied du digest. Nouveau code de sortie `6` = scoring en échec, priorité 5 > 4 > 6 > 3 > 2.
- **Digest** quand des scores existent :
  - offres triées par score final décroissant ;
  - pour chaque offre : score, recommandation si étage LLM, une ligne d'explication (2 compétences trouvées au plus, 1 manquante au plus), marqueur de confiance faible ;
  - offres sous `min_score` : seulement comptées (« 12 offres sous le seuil ») ;
  - textes de l'explication échappés comme le reste du digest.
- Le rapport d'exécution (`run_sources` et logs) gagne une ligne `match` : offres scorées, exclues par préférence, appels LLM, échecs. Toujours des compteurs seulement.

## 9. Évaluation (M2)

### Jeu de données
- **Annotation par fichier CSV**, sans environnement de développement : l'échantillon est exporté dans un CSV, annoté dans un tableur (Excel, LibreOffice, Numbers ou Google Sheets), puis réimporté (détail ci-dessous). La commande interactive `vigie match label` reste disponible pour un usage local.
- Échantillon **stratifié** par source et par niveau de score, pour ne pas annoter que les offres déjà bien classées.
- Objectif : **150 offres annotées au moins, dont 30 pertinentes au moins**.
- Le jeu annoté est **privé** (table `labels` de la base). Ni lui ni les CSV ne sont jamais commités dans le dépôt public.
- Découpage fixe et reproductible (graine documentée) : 30 % pour régler les poids et la normalisation, 70 % pour mesurer. Aucun réglage sur la partie de mesure.

### Format du CSV d'annotation
- Fichier `labels-AAAA-MM-JJ.csv`, UTF-8 **avec BOM** et séparateur `;` (ouverture directe dans Excel en français), guillemets selon la RFC 4180, une offre par ligne, **ordre aléatoire**.
- Colonnes : `uid`, `label` (vide), `titre`, `entreprise`, `lieu`, `contrat`, `publiée` (jj/mm/aaaa), `source`, `extrait` (500 caractères au plus, retours à la ligne remplacés par des espaces), `lien`.
- **Aucun score ni rang** dans le fichier : l'annotation ne doit pas être influencée par le classement à évaluer.
- **Protection contre l'injection de formules** : toute cellule issue d'une offre qui commence par `=`, `+`, `-`, `@`, une tabulation ou un retour chariot est préfixée d'une apostrophe. Les caractères invisibles et bidirectionnels sont retirés.
- Valeurs acceptées dans `label`, sans casse ni accents : `p` ou `pertinent` ; `m` ou `peut-etre` ; `n` ou `non` ; cellule vide = non annotée.

### Import
- `vigie match label --import FICHIER` : lit le CSV (avec ou sans BOM, séparateur `;` ou `,` détecté), associe chaque ligne par `uid`, enregistre l'étiquette avec le `profile_hash` courant ; la dernière étiquette d'une offre remplace la précédente.
- Erreurs signalées par **numéro de ligne et motif** (`uid inconnu`, `étiquette invalide`), jamais par contenu ; une ligne en erreur n'empêche pas l'import des autres. Les colonnes autres que `uid` et `label` sont ignorées : modifier un titre dans le tableur n'a aucun effet.
- `--dry-run` : affiche seulement les compteurs (lignes lues, annotées, ignorées, en erreur).
- Résumé final : nombre total d'offres annotées, dont pertinentes, et rappel de l'objectif de la section suivante.

### Workflows d'annotation dans `vigie-run`
Pour annoter sans rien installer, le modèle `examples/vigie-run/` fournit trois workflows (déclenchement manuel ou par dépôt de fichier, même groupe `concurrency` que `radar.yml`, même environnement `radar`, état S3 lu et réécrit comme `radar run`) :
- `match-label-export.yml` (`workflow_dispatch`, entrée `n`, 50 par défaut) : produit le CSV et le dépose en **artefact** du run (conservation 1 jour). Le dépôt étant privé, l'artefact n'est visible que de ses collaborateurs. L'utilisateur le télécharge depuis l'onglet Actions.
- `match-label-import.yml` (déclenché par un push sur `labels/*.csv`, ou à la main) : l'utilisateur dépose le CSV annoté dans `labels/` de `vigie-run` (interface web GitHub, bouton « Add file > Upload files ») ; le workflow importe les étiquettes, renvoie l'état vers S3 et affiche le résumé (compteurs seulement).
- `match-eval.yml` (`workflow_dispatch`) : produit le rapport d'évaluation en artefact ; il ne contient que des agrégats et peut être copié dans `docs/eval/` du dépôt public.

### Variantes comparées
| Variante | Description |
|---|---|
| `baseline:date` | classement actuel du digest (par date) |
| `baseline:lexical` | score lexical seul |
| `baseline:tfidf` | similarité TF-IDF profil/offre, sans embeddings |
| `emb:<fournisseur>:<modèle>@<dim>` | score sémantique seul, un par modèle candidat (2 à 3 modèles) ; comparaison principale : `emb:bedrock:us.cohere.embed-v4:0@1536` contre `emb:openrouter:cohere/embed-5-pro@1536` |
| `hybrid:<modèle>` | score hybride avec le meilleur modèle |
| `hybrid+llm:<modèle OpenRouter>` | M3 : étage LLM sur les N meilleures ; plusieurs modèles comparables en changeant seulement la configuration |

### Métriques
- `precision@5`, `precision@10`, `nDCG@10` (gain : pertinent = 2, peut-être = 1), `recall@20`.
- Pour chaque variante : temps de calcul par offre et coût estimé par exécution (pour les embeddings OpenRouter, à partir des jetons enregistrés).
- Intervalles de confiance par bootstrap (1 000 tirages) sur la partie de mesure : un écart dans l'intervalle n'est pas présenté comme un gain.

### Rapport
- `vigie match eval` produit un rapport Markdown : tableau des métriques par variante, graphique simple (SVG), taille du jeu, date, version du profil (hash tronqué), sans aucun titre d'offre ni nom d'entreprise.
- Le rapport est publiable : `docs/eval/match-YYYY-MM-DD.md` dans le dépôt public, généré dans `vigie-run` puis copié à la main.
- La CI du dépôt public teste le code d'évaluation sur un **petit jeu fictif** (`tests/match/fixtures/eval_fictif.json`), jamais sur des données réelles.

### Décisions tirées de l'évaluation
- Modèle d'embedding par défaut, poids, normalisation, seuil `min_score`.
- Activation par défaut de l'étage LLM seulement si `hybrid+llm` dépasse `hybrid` au-delà de l'intervalle de confiance sur `precision@10` ou `nDCG@10`.
- Ces décisions sont reportées dans cette spec (version suivante), avec le rapport qui les justifie.

## 10. CLI

```
vigie match score   [--config PATH] [--db PATH] [--all] [--dry-run]   # score les offres non scorées (ou toutes)
vigie match explain UID [--config PATH] [--db PATH]                    # détail d'un score (privé : affiche l'offre)
vigie match label   [--config PATH] [--db PATH] [--n 20] [--relabel]   # annotation interactive (M2, usage local)
vigie match label   --export FICHIER [--n 50] [--relabel]              # CSV à annoter (M2)
vigie match label   --import FICHIER [--dry-run]                       # import du CSV annoté (M2)
vigie match eval    [--config PATH] [--db PATH] [--output PATH]        # rapport d'évaluation (M2)
vigie match check   [--config PATH]                                    # profil, modèle, secrets, sans appel réseau
```
- `explain`, `label` et le CSV exporté contiennent des offres réelles : à n'utiliser qu'en local ou dans le dépôt privé, jamais dans le dépôt public.
- `score` est appelé automatiquement par `radar run` (section 8) ; la commande sert au recalcul, par exemple après un changement de profil.

## 11. Arborescence

```
src/vigie/match/
├── profile.py          # schéma, normalisation, synonymes, profile_hash
├── text.py             # préparation des textes offre et profil
├── embedders/          # base.py, local.py, bedrock.py, openrouter.py
├── scoring.py          # étages 0 et 1, explication
├── judge/              # M3 : base.py, openrouter.py, prompt_v1.md
├── store.py            # tables embeddings, scores, labels
├── evaluation/         # M2 : dataset.py, metrics.py, variants.py, report.py
└── cli.py
config/profile.example.yaml
tests/match/
docs/eval/              # rapports d'évaluation publiés (agrégats seulement)
```

## 12. Tests

- Profil : schéma, synonymes, `profile_hash` stable, invalidation au changement.
- Scoring : préférences (exclusions et pénalités, valeurs inconnues jamais pénalisées), couverture lexicale, normalisation fixe, bornes 0-100, explication complète, confiance faible.
- Embedders : faux fournisseur déterministe pour tous les tests ; `local` et `bedrock` testés avec des doubles (aucun téléchargement de modèle ni appel réseau en CI) ; pour `bedrock` : corps de requête Embed v4 (`input_type` selon `kind`, `embedding_types`, `output_dimension`), les deux formes de réponse, réponse au nombre ou à la dimension incorrects, découpage par 96, identifiants avec et sans préfixe de profil, refus de Titan et de Cohere v3 ; pour `openrouter`, avec un faux serveur (`respx`) : corps de requête (`model`, `input`, `dimensions`, `encoding_format`, type d'entrée si l'API le permet), dimension reçue incorrecte, erreur HTTP, usage enregistré, clé jamais journalisée ; vecteurs normalisés ; cache par `text_hash`.
- Intégration : `radar run` avec `match` activé trie le digest par score ; panne de `match` : digest envoyé quand même et code 6.
- Évaluation : métriques vérifiées sur des cas calculés à la main ; découpage reproductible ; rapport sans titre ni entreprise (test qui le vérifie).
- CSV d'annotation : aller-retour export puis import ; BOM et séparateur ; absence de score ; neutralisation des formules (`=`, `+`, `-`, `@`) ; étiquettes acceptées et refusées ; `uid` inconnu ; colonnes modifiées sans effet ; messages d'erreur sans contenu d'offre.
- Workflows d'annotation du modèle : contrôles statiques (déclencheurs, artefact à conservation courte, `concurrency` partagé, aucun `echo` de contenu).
- LLM (M3), avec un faux serveur OpenRouter (`respx`) : corps de requête (modèle lu dans la configuration, `response_format` strict, `require_parameters`, `data_collection: "deny"`), schéma de sortie, réponse invalide, refus du paramètre par le modèle (étage ignoré, score hybride conservé), usage enregistré, cache incluant le modèle, budget, offres hostiles, offre `suspicious` jamais envoyée, clé jamais journalisée.
- Couverture visée : 85 % sur `src/vigie/match`.

## 13. Critères d'acceptation

### M1
- [ ] `vigie match check` valide un profil et la configuration, sans appel réseau.
- [ ] Le digest réel est trié par score, avec une ligne d'explication par offre.
- [ ] Les embeddings d'une offre ne sont jamais recalculés si son texte n'a pas changé.
- [ ] Une panne du fournisseur d'embeddings laisse partir le digest (code 6).
- [ ] Aucune donnée de profil ou d'offre réelle dans le dépôt public.

### M2
- [ ] Annotation possible sans environnement de développement : export, annotation dans un tableur, import, entièrement via les workflows de `vigie-run`.
- [ ] 150 offres annotées au moins, dont 30 pertinentes.
- [ ] Rapport comparant au moins `baseline:date`, `baseline:tfidf`, Cohere Embed v4 (Bedrock) et Cohere Embed 5 Pro (OpenRouter) en 1536 dimensions, et `hybrid`, avec intervalles de confiance.
- [ ] Rapport publié dans `docs/eval/`, sans titre d'offre ni nom d'entreprise.
- [ ] Modèle par défaut, poids et seuil fixés à partir du rapport et reportés dans la spec.

### M3
- [ ] Étage LLM évalué contre `hybrid` ; activé par défaut seulement si le gain dépasse l'intervalle de confiance.
- [ ] Tests d'injection verts ; aucune offre `suspicious` envoyée au LLM.
- [ ] Coût par exécution mesuré et borné par la configuration.
- [ ] Changement de modèle en modifiant seulement la configuration de `vigie-run`, sans PR dans le dépôt public.

## 14. Ordre d'implémentation suggéré

1. `profile.py`, `config/profile.example.yaml`, section `match` de la configuration, `vigie match check`.
2. `text.py`, interface `Embedder`, faux fournisseur, stockage des embeddings.
3. `scoring.py` (étages 0 et 1) et explication, avec le faux fournisseur.
4. Fournisseur `local`, puis fournisseur `bedrock` (permission IAM documentée dans `examples/vigie-run/`). Fait ; 1.3 : passage à Cohere Embed v4 (section 5), retrait de Titan et de Cohere v3, champs `region` et `dimensions`, mise à jour de la section Bedrock de `examples/vigie-run/README.md` (ARN du profil d'inférence et des régions de destination, activation Marketplace, localisation des données).
5. Intégration dans `radar run` et dans le digest, code de sortie 6.
6. M2 : `label`, jeu de données, métriques, variantes, rapport (fait).
6 bis. M2 : export et import CSV, workflows `match-label-export.yml`, `match-label-import.yml` et `match-eval.yml` dans `examples/vigie-run/` ; premier rapport réel.
6 ter. Fournisseur d'embeddings `openrouter` (section 5), candidat `cohere/embed-5-pro@1536` dans la configuration d'exemple de `vigie-run`, Bedrock passé en 1536 dans cette même configuration ; exemple LLM `mistralai/mistral-large-4-0`. À faire avant l'étape 7, pour que l'évaluation compare les deux modèles Cohere.
7. Mise à jour de la spec avec les choix issus de l'évaluation.
8. M3 : interface `Judge` et fournisseur OpenRouter (modèle choisi par la configuration), prompt versionné, sortie structurée stricte, protections, cache et budget ; secret `OPENROUTER_API_KEY` documenté dans `examples/vigie-run/` ; évaluation `hybrid+llm` sur au moins deux modèles OpenRouter.

Livrer par petites PR, une étape par PR, chacune avec ses tests ; décisions hors spec dans la description de la PR (section 18 de `radar`).

## Journal des modifications

- **1.4 (01/12/2026)** : troisième fournisseur d'embeddings `openrouter` (Cohere Embed 5 Pro), comparé à Cohere Embed v4 sur Bedrock à dimension égale (1536) ; `dimensions` obligatoire pour OpenRouter ; section `evaluation` de la configuration documentée ; Mistral Large 4 retenu comme modèle de l'étage LLM dans `vigie-run` (configuration, pas code).
- **1.3 (01/12/2026)** : embeddings Bedrock limités à Cohere Embed v4, Titan Text Embeddings V2 et Cohere Embed Multilingual v3 n'étant plus disponibles dans `us-west-1` ; profil d'inférence `us.cohere.embed-v4:0`, permissions IAM correspondantes ; champs `embeddings.region` et `embeddings.dimensions` ; nom d'embedder incluant la dimension.
- **1.2 (27/11/2026)** : étage LLM via OpenRouter au lieu d'Anthropic ou Bedrock ; modèle choisi par la configuration, jamais écrit dans le code ; sortie structurée stricte avec `require_parameters`, `data_collection: "deny"`, suivi de l'usage ; secret `OPENROUTER_API_KEY` ; évaluation sur plusieurs modèles.
- **1.1 (25/11/2026)** : annotation par fichier CSV (export, tableur, import) et workflows d'annotation et d'évaluation dans `vigie-run`, pour annoter sans environnement de développement ; protection contre l'injection de formules ; aucun score dans le fichier à annoter.
- **1.0 (24/11/2026)** : version initiale.

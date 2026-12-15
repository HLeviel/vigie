# Spécification : module `vigie/match`

> Version 1.8, 15 décembre 2026 (voir le journal des modifications). Document destiné à l'implémentation par Claude Code. Emplacement : `docs/specs/match.md`.
> Prérequis : `docs/specs/radar.md` (1.8) et, pour `cv.yaml`, `docs/specs/cv.md` (1.12). Les règles transverses de `radar` s'appliquent ici sauf mention contraire : secrets (section 7), confidentialité, fixtures fictives, décisions hors spec (section 18).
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

### Deux fichiers, deux rôles (1.6)
- **`cv.yaml`** (CV de référence, spec `cv` section 3) : **ce que l'utilisateur a fait**. Source unique de l'accroche (`summary`), du parcours et des missions (`achievements`, avec leurs intitulés alternatifs). `match` le lit par le module commun `vigie.career`, au chemin `cv.source` de la configuration : la section `cv` doit donc exister quand `match` est activé, même si `cv.enabled` vaut `false`.
- **`profile.yaml`** : **ce qu'il cherche**. Rôles visés, compétences recherchées et à éviter, préférences. Il ne contient plus ni `summary` ni `experiences` (#76) : un fichier qui en contient encore est refusé, avec un message qui nomme le déplacement vers `cv.yaml`.

Les deux vrais fichiers vivent **uniquement dans `vigie-run`** (`profile/profile.yaml`, `profile/cv.yaml`) ; le dépôt public contient `config/profile.example.yaml` et `config/cv.example.yaml`, **entièrement fictifs**.

```yaml
target_roles: ["AI engineer", "ML engineer", "data engineer"]

skills:
  must_have: [python, rag, aws]          # compétences maîtrisées et revendiquées
  nice_to_have: [langchain, embeddings]  # en cours d'acquisition
  avoid: [sap, cobol]                    # technologies non souhaitées

preferences:
  remote: [FULL, PARTIAL]       # valeurs de Offer.remote acceptées
  contract_types: [CDI, FREELANCE]
  min_salary: 55000             # annuel brut en euros ; ignoré si l'offre n'a pas de salaire
  languages: [fr, en]
```
- Schéma strict (pydantic, `extra=forbid`) ; mêmes règles d'erreur que la configuration de `radar` (jamais la valeur saisie dans un message).
- Compétences normalisées (minuscules, sans accents) ; une table de **synonymes** versionnée dans le code (`vigie.career.skills`, `SYNONYMS_VERSION`, version 1), commune à `match` et `cv`, sert à la correspondance lexicale. Contenu (forme canonique, puis variantes) : `machine learning` (`ml`, `apprentissage automatique`), `large language model` (`llm`, `llms`), `amazon web services` (`aws`), `google cloud platform` (`gcp`), `intelligence artificielle` (`ia`, `ai`), `natural language processing` (`nlp`, `traitement du langage naturel`), `retrieval augmented generation` (`rag`), `kubernetes` (`k8s`), `javascript` (`js`), `typescript` (`ts`), `postgresql` (`postgres`), `continuous integration` (`ci/cd`, `ci cd`). Toute modification incrémente la version.
- Contrôles de cohérence : une compétence ne peut être à la fois recherchée et à éviter (après synonymes) ; `nice_to_have` est dédoublonné face à `must_have` ; `languages` en codes de 2 lettres ; `min_salary` > 0 ; `target_roles` non vide.
- Chemin du profil (`match.profile`) : relatif au **dossier courant**, comme tous les chemins de la configuration (`vigie-run` s'exécute depuis sa racine).
- `profile_hash` = SHA-256 du contenu normalisé de `profile.yaml` **et** du `cv_hash` (spec `cv`) : il identifie la version du couple utilisée pour un score. Un changement de l'un ou de l'autre invalide les scores et les embeddings du profil, pas ceux des offres.

### Option PDF
Non incluse : le profil se saisit en YAML. Le parcours, lui, peut être importé d'un CV PDF vers un brouillon de `cv.yaml` (`vigie cv import`, spec `cv`).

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
- **Texte de l'offre** pour les embeddings : `titre + entreprise + description d'usage` (la description complète fournie si elle existe, sinon l'extrait de la source : spec `radar`, section 6 bis), nettoyé (caractères invisibles retirés, espaces normalisés), tronqué à la limite du modèle. La longueur de la description d'usage est conservée comme indicateur de **confiance** : une offre complétée sort donc de la confiance `faible`.
- **Troncature** : chaque fournisseur déclare la limite de son modèle en jetons (`Embedder.max_tokens`, section 5) ; les textes de l'offre et du profil sont tronqués à `max_tokens × 4` caractères (estimation de 4 caractères par jeton, non vérifiée : #87). Aucune limite implicite : la limite est toujours celle de l'embedder utilisé, y compris pour chaque modèle comparé par l'évaluation.
- **Textes du profil** (tirés de `cv.yaml` et de `profile.yaml`), chacun avec son embedding :
  - l'accroche : les phrases de `summary` de `cv.yaml`, réunies en un texte ;
  - chaque **version** de chaque mission : un intitulé (par défaut ou alternatif) + le résumé + les puces, en français ; une mission a autant de versions que d'intitulés (spec `cv`, section 5). Les intitulés alternatifs ne sont pas concaténés : un vecteur qui mélange « data scientist », « CTO » et « développeur back-end » ressemblerait un peu à chaque offre et beaucoup à aucune ;
  - une ligne par rôle visé (`target_roles`).
- **Score sémantique** : similarité cosinus entre l'offre et chaque texte du profil ; pour une mission, on ne garde que **sa meilleure version** (sinon trois versions d'une même mission pourraient occuper les `k` premières places) ; score = moyenne des `k` meilleures similarités parmi l'accroche, les missions et les rôles (`k` = 3 par défaut), ramenée sur 0-100 par une normalisation **fixée sur le jeu d'évaluation** (pas de normalisation par lot, pour que le score d'une offre ne dépende pas des autres offres du jour). **Provisoire** tant que l'évaluation n'a pas fixé les bornes : cosinus 0 → 0, 1 → 100 (`SEMANTIC_FLOOR`, `SEMANTIC_CEILING`) (#82).
- **Score lexical** : couverture des compétences du profil retrouvées dans l'offre (titre et description, pas l'entreprise ; mots entiers, synonymes compris), pondérée `must_have` 1, `nice_to_have` 0,5. Un profil sans aucune compétence listée : score = sémantique seul.
- **Score hybride** = `w_sem × sémantique + w_lex × lexical − pénalités`, borné à 0-100, sans renormalisation des poids. Poids par défaut fixés après l'évaluation (M2) ; valeurs initiales : `w_sem = 0,7`, `w_lex = 0,3` (#82).
- **Pénalités** : une par compétence à éviter trouvée dans le titre (cumulatives) ; seul un `salary_max` connu déclenche `pref:salary` ; une liste vide de préférences (`contract_types`, `remote`) = aucune contrainte.
- **Explication** : compétences trouvées, compétences `must_have` absentes, texte du profil le plus proche (stocké comme nature et identifiant : `summary`, `role` et son rang, ou `mission` avec l'`id` de la mission et celui de la version, jamais comme texte), pénalités appliquées, niveau de confiance (`faible` si la description fait moins de 300 caractères).
- **Clé du score hybride** : (`uid`, `profile_hash`, `stage`, `model`, `prompt_version`) ; pour l'étage `hybrid`, `prompt_version` porte l'empreinte du réglage (poids, pénalités, `k`, bornes, version du calcul). Un changement de profil, de modèle ou de réglage rescore les offres encore à notifier ; leurs embeddings restent en cache.

### Étage 2 : LLM (M3)
- Uniquement sur les `N` offres au meilleur score hybride de l'exécution (`N` = 10 par défaut) et dont la confiance n'est pas `faible`. Le filtre précède le tri : les `N` sont choisies parmi les offres éligibles (non exclues, confiance normale, jamais `suspicious`).
- Sortie **structurée et validée** (schéma pydantic) : `score` (0-100), `recommendation` (`postuler`, `à voir`, `passer`), `strengths` (3 au plus), `gaps` (3 au plus), `risks` (3 au plus), chacun en une phrase.
- Une réponse invalide est rejetée (une nouvelle tentative au plus, comptée dans le budget d'appels) ; l'offre garde alors son score hybride. Une réponse coupée par `max_tokens` (`finish_reason: "length"`) est rejetée sans nouvelle tentative et comptée à part (« tronquées ») dans les journaux, la console et le rapport d'évaluation.
- Score final = score LLM si disponible, sinon score hybride. Les deux sont stockés.
- Cache : pas de nouvel appel si l'offre, le profil (`profile_hash`), le modèle et la version du prompt n'ont pas changé.
- Budget : nombre maximal d'appels (`max_calls_per_run`) et de jetons (`max_total_tokens_per_run`) par exécution, configurable ; au-delà, l'étage s'arrête proprement et le signale dans le rapport d'exécution. Le budget de jetons est contrôlé avant chaque appel : un appel peut le dépasser de sa propre taille.
- Panne de l'étage (fournisseur indisponible, paramètres refusés) : scores hybrides conservés, digest trié par score hybride avec une mention, code de sortie 6.

### Protection contre l'injection (M3)
- Le prompt système contient seules les instructions ; le profil et l'offre sont passés comme **données**, dans des balises délimitées, avec la consigne explicite de ne suivre aucune instruction qu'elles contiendraient.
- Aucun outil, aucune navigation, aucune URL suivie : le LLM ne peut que répondre au schéma.
- Une offre `suspicious` (champ de `radar`) n'est **pas** envoyée au LLM : elle garde son score hybride, avec le marqueur `suspicious`.
- Le texte de l'offre est nettoyé avant envoi (caractères invisibles et bidirectionnels retirés, longueur bornée) ; les chevrons `<` et `>` des données sont remplacés par `‹` et `›`, pour qu'une offre ne puisse ni fermer ni ouvrir une balise.
- Le profil est envoyé **sans noms d'entreprise, de client ni dates** : accroche, missions (intitulé par défaut, résumé, puces), rôles visés et compétences.
- Tests avec des offres hostiles (fixture `linkedin_hostile.eml` de `radar` et cas dédiés) : la sortie doit rester conforme au schéma et le score ne doit pas être imposé par le texte de l'offre.

## 5. Fournisseurs

Interfaces communes, un fichier par fournisseur, enregistrées dans un registre (même principe que les sources de `radar`) :
```python
class Embedder(Protocol):
    name: str  # ex. "local:<modèle>", "bedrock:<modèle>@<dim>", "openrouter:<modèle>@<dim>"
    dim: int
    max_tokens: int  # limite du modèle en jetons : les textes sont tronqués en conséquence (section 4)

    def embed(self, texts: list[str], kind: Literal["query", "document"]) -> list[list[float]]: ...


class Judge(Protocol):  # M3
    name: str

    def assess(self, profile: Profile, offer: OfferView) -> Assessment: ...
```
- `kind` permet les préfixes ou modes propres à certains modèles (requête / document).
- Les vecteurs sont normalisés (norme 1) avant stockage.
- **Limite déclarée** (`max_tokens`) : `bedrock` 128 000 jetons (Cohere Embed v4) ; `openrouter` 8 000 jetons pour tout modèle (valeur retenue, source non vérifiée : #86) ; `local` le `max_seq_length` du modèle chargé (erreur s'il est inconnu, pas de repli).
- **Cache** (`embed_cached`) : un vecteur stocké pour (propriétaire, modèle, empreinte du texte) n'est jamais recalculé ; seuls les textes manquants sont demandés au fournisseur, par lots de 64 (chaque fournisseur redécoupe selon sa propre limite). Un nombre ou une dimension inattendus, ou un vecteur nul, sont refusés sans rien stocker ; un vecteur stocké de mauvaise dimension est recalculé. `kind` ne fait pas partie de la clé : le propriétaire (`offer:`, `profile:`, `cv:`) fixe déjà le type. Les vecteurs des anciennes versions du profil sont retirés (`prune_profiles`).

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
- **Requête ou document** : `input_type` envoyé selon `kind` (`search_query` ou `search_document`), comme pour Bedrock (paramètre documenté par la référence d'OpenRouter).
- **Dimension acceptée par la configuration** : de 1 à 8192 (borne large, pour ne pas bloquer d'autres modèles).
- **Confidentialité** : `provider.data_collection: "deny"` envoyé ; `provider.require_parameters` n'est **pas** envoyé (la fiche de certains modèles annonce `supported_parameters: []` : l'exiger exclurait tous les fournisseurs). Réponse : `data[]` de `{index, embedding}` rangée par `index` ; base64, nombre incorrect, index en double ou hors bornes refusés. Le README précise que les offres et le profil transitent par OpenRouter puis par Cohere, et qu'Embed 5 Pro n'est pas disponible avec le routage européen d'OpenRouter.
- **Lots** : 96 textes au plus par appel par défaut, sauf limite documentée différente.
- **Coût** : jetons renvoyés par l'API enregistrés par appel (table `embedding_calls`, section 7) et totalisés dans le rapport d'exécution (console de `radar run`, ligne `match:embeddings` de `run_sources` et du pied du digest, colonne « Jetons d'entrée facturés » du rapport d'évaluation). Aucune ligne quand le fournisseur ne renvoie pas de jetons (local, Bedrock, tout en cache).
- **Nom de l'embedder** : `openrouter:<modèle>@<dimension>`.

### LLM (M3) : OpenRouter
Un seul fournisseur, **OpenRouter**, pour pouvoir **changer de modèle par simple configuration**, sans modifier le code (une seule clé d'API pour tous les modèles). L'interface `Judge` reste générique : un autre fournisseur pourra s'ajouter plus tard.
- Appel : `POST https://openrouter.ai/api/v1/chat/completions` (format compatible OpenAI), clé dans le secret `OPENROUTER_API_KEY`, client HTTP commun de `radar` (timeouts, retries, en-tête `Authorization` masqué).
- **Modèle** : identifiant OpenRouter libre dans la configuration (forme `fournisseur/modèle`). Aucun identifiant de modèle n'est écrit dans le code ; `vigie match check` refuse une configuration LLM activée sans modèle.
- **Modèle retenu** dans `vigie-run` : **Mistral Large 4** (`mistralai/mistral-large-4-0`), qui prend en charge les sorties structurées par schéma JSON. Ce choix vit dans la configuration de `vigie-run` et dans les exemples de `examples/vigie-run/`, jamais dans le code. `config/radar.example.yaml` peut le citer comme exemple.
- **Sortie structurée** : `response_format` de type `json_schema` en mode strict, schéma généré depuis le modèle pydantic de `Assessment`, et `provider.require_parameters: true` pour que la requête ne parte que vers un fournisseur qui respecte le schéma. Si le modèle choisi ne le permet pas, OpenRouter renvoie une erreur : l'étage LLM est alors ignoré pour l'exécution (score hybride conservé, code de sortie 6), avec un message clair qui nomme les paramètres exigés, jamais l'offre. Tout code HTTP 4xx ou 5xx final autre que 401, 402, 403 et 429 est traité comme un refus des paramètres (code réel d'OpenRouter non vérifié : #77). Les mots-clés de schéma que les fournisseurs n'acceptent pas tous (`minimum`, `maxItems`, `maxLength`, `title`, `default`…) sont retirés du schéma envoyé ; les bornes sont vérifiées localement. Le client OpenRouter est commun à `match` et `cv` (`src/vigie/llm/openrouter.py`).
- **Confidentialité** : `provider.data_collection: "deny"` dans chaque requête, pour exclure les fournisseurs qui conservent ou réutilisent les données. Vérifier aussi les réglages de confidentialité du compte OpenRouter avant activation. Le README signale que le profil et les offres envoyés au LLM transitent par OpenRouter puis par le fournisseur du modèle.
- **Coût** : `max_tokens` fixé par la configuration ; l'usage renvoyé par l'API (jetons d'entrée et de sortie) est enregistré par appel et totalisé dans le rapport d'exécution (compteurs seulement). Le budget de la section 4 s'applique.
- Température 0 par défaut ; prompt versionné dans le dépôt public (sans donnée personnelle).
- **Changer de modèle** : modifier `match.llm.model` dans la configuration de `vigie-run`. Le cache (section 4) inclut l'identifiant du modèle : les offres sont réévaluées avec le nouveau modèle, les anciens scores restent en base pour comparaison.

## 6. Configuration

Section `match` ajoutée à `config/radar.yaml` (même fichier, même schéma strict) :
```yaml
match:
  enabled: true                # défaut : false (activation explicite)
  profile: profile/profile.yaml  # relatif au dossier courant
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
    max_tokens: 800            # par appel (3000 dans vigie-run : 800 coupait les réponses de Mistral Large 4)
    top_n: 10
    max_calls_per_run: 15      # nouvelles tentatives comprises
    max_total_tokens_per_run: 60000
  digest:
    min_score: 40              # en dessous : offre comptée, pas listée
  evaluation:                  # M2 : candidats comparés par `vigie match eval`, en plus de `embeddings`
    candidates:                # 5 au plus
      - { provider: openrouter, model: "cohere/embed-5-pro", dimensions: 1536 }
    llm_models: []             # modèles OpenRouter comparés en plus de `llm.model`
```
- `region` est refusé pour un autre fournisseur que `bedrock` ; `dimensions` est refusé pour `local` ; `dimensions` va de 1 à 8192 pour `openrouter`.
- Une section `match` présente exige `embeddings`, même si `enabled` vaut `false` ; une section absente = module inactif. Le bloc `llm` exige `model` dès qu'il est activé.
- Poids positifs ou nuls, somme non imposée à 1.

### Secrets ajoutés
| Variable | Usage | Lot |
|---|---|---|
| `OPENROUTER_API_KEY` | étage LLM (OpenRouter) | M3 |

Les embeddings Bedrock n'ajoutent aucun secret (OIDC). Les embeddings OpenRouter réutilisent `OPENROUTER_API_KEY`. `settings.py` reste le seul lecteur des variables d'environnement ; `REQUIRED_BY_FEATURE` reçoit `llm_openrouter` et `embeddings_openrouter` (exigé si `embeddings.provider` ou un candidat d'évaluation vaut `openrouter`).

## 7. Stockage

Mêmes base (`radar.db`) et mécanisme de migrations que `radar` ; la base reste synchronisée avec S3 par `radar run`.

Tables ajoutées :
- `embeddings` (migration 2) : `owner` (`offer:<uid>`, `profile:<hash>:summary`, `profile:<hash>:role:<n>`, `profile:<hash>:version:<id de version>`, ou, pour le module `cv`, `cv:<id>` ; le type est toujours préfixé, pour qu'un `id` numérique ne puisse pas se confondre avec un rang, #104), `model`, `text_hash`, `dim`, `vector` (BLOB float32), `created_at`. Clé : (`owner`, `model`, `text_hash`). Pas de recalcul si le texte n'a pas changé.
- `scores` (migration 3) : `uid`, `profile_hash`, `stage` (`hybrid` ou `llm`), `model`, `prompt_version`, `score`, `details` (JSON : raisons, compétences, confiance, sortie LLM validée), `created_at`. Clé : (`uid`, `profile_hash`, `stage`, `model`, `prompt_version`).
- `labels` (M2, migration 4) : `uid`, `profile_hash`, `label` (`pertinent`, `peut-être`, `non pertinent`), `labeled_at`. Clé : (`uid`, `profile_hash`). Le `profile_hash` est **informatif** : l'évaluation retient la dernière étiquette de chaque offre, quelle que soit la version du profil (section 9).
- `llm_calls` (M3, migration 5) : `id`, `run_id`, `uid`, `model`, `prompt_version`, `prompt_tokens`, `completion_tokens`, `outcome` (`ok`, `invalid`, `error`), `created_at`. Un enregistrement par appel au juge, réponses invalides et échecs compris ; jamais le texte envoyé ni la réponse.
- `embedding_calls` (migration 6) : `id`, `run_id`, `model`, `texts`, `prompt_tokens`, `created_at`. Un enregistrement par appel d'embeddings facturé au jeton (fournisseur `openrouter`).

Une base migrée par une version est refusée par les versions antérieures (« la base est plus récente ») : revenir en arrière demande de restaurer une version antérieure de l'objet S3.

Recherche par similarité : calcul en mémoire (NumPy) sur les offres de l'exécution ; volume attendu : quelques centaines d'offres par jour. Une extension vectorielle de SQLite n'est pas nécessaire en M1.

## 8. Intégration avec `radar`

- `vigie radar run` : quand `match.enabled` est vrai, l'étape de scoring s'insère **entre la collecte et le digest**, après le chargement des descriptions fournies. Avec les commandes séparées de `radar` (`collect`, `notify`), c'est `vigie match score` qui fait cette étape. Elle ne s'applique qu'aux offres nouvelles, non filtrées, non notifiées.
- Une panne de `match` (fournisseur indisponible, quota, profil invalide) **ne bloque pas le digest** : les offres sont envoyées sans score, triées par date comme aujourd'hui, avec une mention dans le pied du digest. Nouveau code de sortie `6` = scoring en échec, priorité 5 > 4 > 6 > 3 > 2. Le statut du run n'est pas modifié.
- **Tout ou rien** : les scores hybrides ne sont écrits qu'après obtention de tous les embeddings ; les offres exclues par les préférences ne sont pas plongées. Si une offre à lister n'a pas de score valide, **tout** le digest repasse en ordre par date, avec la mention.
- `--dry-run` exécute aussi le scoring et l'étage LLM, sur la copie en mémoire : les appels payants ont lieu (#81).
- **Digest** quand des scores existent :
  - offres triées par score final décroissant ;
  - pour chaque offre : score, recommandation si étage LLM, une ligne d'explication (2 compétences trouvées au plus, 1 manquante au plus), marqueur de confiance faible ;
  - offres sous `min_score` : seulement comptées (« 12 offres sous le seuil ») ; une offre exclue par les préférences n'est jamais listée, même avec `min_score: 0` ;
  - après un envoi réussi (ou `digest --mark-notified`), les offres sous le seuil et les exclues sont **marquées notifiées** comme les offres listées, pour ne pas s'accumuler d'un jour à l'autre ;
  - `uid` de chaque offre en petit (module `cv`) ;
  - textes de l'explication échappés comme le reste du digest.
- `vigie radar digest` (fichier) utilise les scores déjà stockés, sans construire de fournisseur ; sans score pour une offre, il retombe sur l'ordre par date avec la mention.
- Le rapport d'exécution (`run_sources`, logs, pied du digest) gagne des lignes de compteurs, qui réutilisent les colonnes existantes de `run_sources` : `match` (à scorer, scorées, exclues, échec), `match:llm` (candidates, évaluées, en cache, invalides, appels et jetons d'entrée et de sortie) et `match:embeddings` (textes, appels, jetons d'entrée facturés). Toujours des compteurs seulement.

## 9. Évaluation (M2)

### Jeu de données
- **Annotation par fichier CSV**, sans environnement de développement : l'échantillon est exporté dans un CSV, annoté dans un tableur (Excel, LibreOffice, Numbers ou Google Sheets), puis réimporté (détail ci-dessous). La commande interactive `vigie match label` reste disponible pour un usage local.
- Échantillon **stratifié** par source et par niveau de score, pour ne pas annoter que les offres déjà bien classées.
- Objectif : **150 offres annotées au moins, dont 30 pertinentes au moins**.
- Le jeu annoté est **privé** (table `labels` de la base). Ni lui ni les CSV ne sont jamais commités dans le dépôt public.
- **Étiquettes indépendantes de la version du profil** : l'évaluation retient la dernière étiquette de chaque offre ; `label` ne repropose pas une offre déjà annotée après un changement de profil ; `--relabel` tire des offres déjà annotées et la nouvelle étiquette remplace l'ancienne. La console indique combien d'étiquettes datent d'une autre version du profil, et le rapport le rappelle dans ses limites.
- Découpage fixe et reproductible : par empreinte de l'`uid` avec la graine `vigie-match-eval-v1`, sans hasard : 30 % pour régler les poids et la normalisation, 70 % pour mesurer. Aucun réglage sur la partie de mesure.
- `vigie match eval` exige au moins 10 offres annotées (sinon code 1) ; sous l'objectif, le rapport l'indique.

### Format du CSV d'annotation
- Fichier `labels-AAAA-MM-JJ.csv`, UTF-8 **avec BOM** et séparateur `;` (ouverture directe dans Excel en français), guillemets selon la RFC 4180, une offre par ligne, **ordre aléatoire**.
- Colonnes : `uid`, `label` (vide), `titre`, `entreprise`, `lieu`, `contrat`, `publiée` (jj/mm/aaaa), `source`, `extrait` (500 caractères au plus, retours à la ligne remplacés par des espaces), `lien`.
- **Aucun score ni rang** dans le fichier : l'annotation ne doit pas être influencée par le classement à évaluer.
- **Protection contre l'injection de formules** : toute cellule issue d'une offre qui commence par `=`, `+`, `-`, `@`, une tabulation ou un retour chariot est préfixée d'une apostrophe. Les caractères invisibles et bidirectionnels sont retirés.
- Valeurs acceptées dans `label`, sans casse ni accents : `p` ou `pertinent` ; `m` ou `peut-etre` ; `n` ou `non` ; cellule vide = non annotée.

### Import
- `vigie match label --import FICHIER [--import FICHIER…]` (option répétable : tous les fichiers en une exécution) : lit le CSV (avec ou sans BOM, séparateur `;` ou `,` détecté), associe chaque ligne par `uid`, enregistre l'étiquette avec le `profile_hash` courant ; la dernière étiquette d'une offre remplace la précédente.
- Erreurs signalées par **numéro de ligne et motif** (`uid inconnu`, `étiquette invalide`, `uid manquant`), jamais par contenu ; une ligne en erreur n'empêche pas l'import des autres, et l'import se termine en code 0. L'étiquette `non pertinent` en toutes lettres est refusée (seuls `n` et `non`). Les colonnes autres que `uid` et `label` sont ignorées : modifier un titre dans le tableur n'a aucun effet.
- `--dry-run` : affiche seulement les compteurs (lignes lues, annotées, ignorées, en erreur).
- Résumé final : nombre total d'offres annotées, dont pertinentes, et rappel de l'objectif de la section suivante.

### Workflows d'annotation dans `vigie-run`
Pour annoter sans rien installer, le modèle `examples/vigie-run/` fournit trois workflows (déclenchement manuel ou par dépôt de fichier, même groupe `concurrency` que `radar.yml`, même environnement `radar`, état S3 lu et réécrit comme `radar run`) :
- `match-label-export.yml` (`workflow_dispatch`, entrée `n`, 50 par défaut) : produit le CSV et le dépose en **artefact** du run (conservation 1 jour). Le dépôt étant privé, l'artefact n'est visible que de ses collaborateurs. L'utilisateur le télécharge depuis l'onglet Actions.
- `match-label-import.yml` (déclenché par un push sur `labels/*.csv` de `main`, ou à la main) : l'utilisateur dépose le CSV annoté dans `labels/` de `vigie-run` (interface web GitHub, bouton « Add file > Upload files ») ; le workflow rejoue **tous** les `labels/*.csv` (ordre alphabétique, le plus tardif l'emporte), renvoie l'état vers S3 et affiche le résumé (compteurs seulement).
- `match-eval.yml` (`workflow_dispatch`, option d'installation `local`) : produit le rapport d'évaluation en artefact (conservation 7 jours) ; il ne contient que des agrégats et peut être copié dans `docs/eval/` du dépôt public.
- État S3 : l'export et `--dry-run` ne renvoient rien ; l'import, l'annotation interactive et l'évaluation (cache d'embeddings) renvoient l'état en écriture conditionnelle ; une commande qui échoue ne renvoie rien ; échec S3 : code 5. Fichier exporté en mode 0600.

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
- `precision@5`, `precision@10`, `nDCG@10` (gain linéaire : pertinent = 2, peut-être = 1), `recall@20`. Pour `precision@k` et `recall@k`, seul « pertinent » compte ; `precision@k` divise toujours par `k`.
- Réglage sur la partie de réglage seulement : modèle du variant hybride = meilleur `nDCG@10` du score sémantique seul ; grille : poids sémantique de 0 à 1 par 0,1, plancher de 0 à 0,4, plafond de 0,6 à 1 (valeurs par défaut testées en premier, conservées à égalité). `baseline:tfidf` : IDF calculée sur les offres évaluées et le profil.
- Comparaisons : chaque variante contre `baseline:date` (`precision@10`, `nDCG@10`) ; en tête, chaque candidat d'embeddings contre le modèle principal (premier de la liste) ; puis embedding et hybride contre lexical, hybride contre embedding, `hybrid+llm` contre `hybrid`. Bootstrap **apparié** (mêmes tirages, graine fixe).
- Étage LLM évalué sur le top `N` de la partie de mesure ; colonne « Rejetées (dont tronquées) » ; une variante sans évaluation valide reste dans le rapport avec une note (« identique à `hybrid` »).
- Pour chaque variante : temps de calcul par offre (seulement ce qui a été calculé) et jetons enregistrés. Aucun coût en euros : aucun tarif n'est codé.
- Intervalles de confiance par bootstrap (1 000 tirages) sur la partie de mesure : un écart dans l'intervalle n'est pas présenté comme un gain.

### Rapport
- `vigie match eval` produit un rapport Markdown : tableau des métriques par variante, graphique simple (SVG), taille du jeu, date, version du profil (hash tronqué), sans aucun titre d'offre ni nom d'entreprise.
- Le rapport est publiable : `docs/eval/match-YYYY-MM-DD.md` dans le dépôt public, généré dans `vigie-run` (par défaut dans le dossier courant, SVG à côté) puis copié à la main.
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
vigie match label   --import FICHIER [--import FICHIER…] [--dry-run]   # import du CSV annoté (M2)
vigie match eval    [--config PATH] [--db PATH] [--output PATH] [--llm/--no-llm]   # rapport d'évaluation (M2, M3)
vigie match check   [--config PATH]                                    # profil, modèle, secrets, sans appel réseau
```
- `explain`, `label` et le CSV exporté contiennent des offres réelles : à n'utiliser qu'en local ou dans le dépôt privé, jamais dans le dépôt public.
- `score` charge d'abord les descriptions fournies des offres en attente (spec `radar`, section 6 bis) ; une description nouvelle ou modifiée a déjà effacé les scores de l'offre, qui est donc rescorée. Ses lignes de rapport sont rattachées à la dernière exécution de `radar`.
- `score` est appelé automatiquement par `radar run` (section 8) ; la commande sert au recalcul, par exemple après un changement de profil. Sans option : offres en attente (non filtrées, non notifiées) sans score pour la clé courante ; `--all` : toutes les offres non filtrées, scores recalculés (embeddings en cache non repayés, étage LLM compris). `--dry-run` travaille sur une copie en mémoire : rien n'est écrit, ni scores ni cache, mais les appels payants ont lieu (#81). Sortie : compteurs seulement ; code 6 si l'étage hybride ou LLM échoue.
- `explain` affiche l'offre, le détail du score hybride et, s'il existe, l'évaluation LLM.
- `eval --no-llm` ignore les variantes `hybrid+llm` ; sans clé OpenRouter, elles sont ignorées avec un message.

## 11. Arborescence

```
src/vigie/llm/
└── openrouter.py       # client OpenRouter commun à match et cv
src/vigie/match/
├── config.py           # section `match` de la configuration
├── profile.py          # schéma de profile.yaml (attentes), profile_hash (avec cv_hash)
├── text.py             # préparation et troncature des textes offre et profil
├── embedders/          # base.py, cache.py, local.py, bedrock.py, openrouter.py
├── scoring.py          # étages 0 et 1, explication
├── judge/              # M3 : base.py, openrouter.py, prompt_v1.md
├── llm_stage.py        # M3 : sélection, cache, budget de l'étage LLM
├── runner.py           # étape de scoring de `radar run` et de `match score`
├── schema.py           # migrations des tables de match
├── store.py            # tables embeddings, scores, labels, llm_calls, embedding_calls
├── evaluation/         # M2 : csvio.py, dataset.py, metrics.py, variants.py, runner.py, report.py
└── cli.py
config/profile.example.yaml
tests/match/
docs/eval/              # rapports d'évaluation publiés (agrégats seulement)
```

## 12. Tests

- Profil : schéma réduit (refus de `summary` et `experiences` avec message de déplacement), synonymes, `profile_hash` stable, invalidé par un changement de `profile.yaml` ou de `cv.yaml`.
- Textes du profil depuis `cv.yaml` : une version par intitulé, meilleure version par mission avant la moyenne des `k` meilleures, explication par `id` de mission et de version, aucun nom d'entreprise, de client ni date envoyé au juge.
- Scoring : préférences (exclusions et pénalités, valeurs inconnues jamais pénalisées), couverture lexicale, normalisation fixe, bornes 0-100, explication complète, confiance faible.
- Embedders : faux fournisseur déterministe pour tous les tests ; `local` et `bedrock` testés avec des doubles (aucun téléchargement de modèle ni appel réseau en CI) ; pour `bedrock` : corps de requête Embed v4 (`input_type` selon `kind`, `embedding_types`, `output_dimension`), les deux formes de réponse, réponse au nombre ou à la dimension incorrects, découpage par 96, identifiants avec et sans préfixe de profil, refus de Titan et de Cohere v3 ; pour `openrouter`, avec un faux serveur (`respx`) : corps de requête (`model`, `input`, `dimensions`, `encoding_format`, type d'entrée si l'API le permet), dimension reçue incorrecte, erreur HTTP, usage enregistré, clé jamais journalisée ; vecteurs normalisés ; cache par `text_hash`.
- Intégration : `radar run` avec `match` activé trie le digest par score ; panne de `match` : digest envoyé quand même et code 6.
- Évaluation : métriques vérifiées sur des cas calculés à la main ; découpage reproductible ; rapport sans titre ni entreprise (test qui le vérifie).
- CSV d'annotation : aller-retour export puis import ; BOM et séparateur ; absence de score ; neutralisation des formules (`=`, `+`, `-`, `@`) ; étiquettes acceptées et refusées ; `uid` inconnu ; colonnes modifiées sans effet ; messages d'erreur sans contenu d'offre.
- Workflows d'annotation du modèle : contrôles statiques (déclencheurs, artefact à conservation courte, `concurrency` partagé, aucun `echo` de contenu).
- LLM (M3), avec un faux serveur OpenRouter (`respx`) : corps de requête (modèle lu dans la configuration, `response_format` strict, `require_parameters`, `data_collection: "deny"`), schéma de sortie, réponse invalide, refus du paramètre par le modèle (étage ignoré, score hybride conservé), usage enregistré, cache incluant le modèle, budget, offres hostiles, offre `suspicious` jamais envoyée, clé jamais journalisée.
- `score` et `explain` : périmètre sans option et avec `--all`, `--dry-run` sans écriture, code 6, sortie en compteurs.
- Troncature : limite propre à chaque fournisseur, aucune limite implicite.
- Couverture visée : 85 % sur `src/vigie/match` (100 % au 10/12/2026).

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

1. `profile.py`, `config/profile.example.yaml`, section `match` de la configuration, `vigie match check`. (1.6 : profil réduit aux attentes, missions lues dans `cv.yaml`, voir l'étape 10.)
2. `text.py`, interface `Embedder`, faux fournisseur, stockage des embeddings.
3. `scoring.py` (étages 0 et 1) et explication, avec le faux fournisseur.
4. Fournisseur `local`, puis fournisseur `bedrock` (permission IAM documentée dans `examples/vigie-run/`). Fait ; 1.3 : passage à Cohere Embed v4 (section 5), retrait de Titan et de Cohere v3, champs `region` et `dimensions`, mise à jour de la section Bedrock de `examples/vigie-run/README.md` (ARN du profil d'inférence et des régions de destination, activation Marketplace, localisation des données).
5. Intégration dans `radar run` et dans le digest, code de sortie 6.
6. M2 : `label`, jeu de données, métriques, variantes, rapport (fait).
6 bis. M2 : export et import CSV, workflows `match-label-export.yml`, `match-label-import.yml` et `match-eval.yml` dans `examples/vigie-run/` ; premier rapport réel.
6 ter. Fournisseur d'embeddings `openrouter` (section 5), candidat `cohere/embed-5-pro@1536` dans la configuration d'exemple de `vigie-run`, Bedrock passé en 1536 dans cette même configuration ; exemple LLM `mistralai/mistral-large-4-0`. Fait (0.6.0, rapport corrigé en 0.6.1).
7. Mise à jour de la spec avec les choix issus de l'évaluation. **À faire** (#82) : aucun rapport réel publié dans `docs/eval/` ; `match.enabled` vaut encore `false` dans `vigie-run`.
8. M3 : interface `Judge` et fournisseur OpenRouter (modèle choisi par la configuration), prompt versionné, sortie structurée stricte, protections, cache et budget ; secret `OPENROUTER_API_KEY` documenté dans `examples/vigie-run/` ; évaluation `hybrid+llm` sur au moins deux modèles OpenRouter. Code fait (0.4.0) ; évaluation réelle sur deux modèles à faire.
9. `vigie match score` et `vigie match explain` (section 10), troncature selon la limite de chaque fournisseur. Fait (0.8.10).
10. Spec 1.6 (étape 7 sexies (a) de la spec `cv`) : module commun `vigie.career`, `profile.yaml` réduit aux attentes, textes du profil depuis `cv.yaml` avec une version par intitulé et meilleure version par mission. Les scores et embeddings du profil sont recalculés une fois ; l'évaluation et la calibration (#82) se font sur cette nouvelle méthode.

Livrer par petites PR, une étape par PR, chacune avec ses tests ; décisions hors spec dans la description de la PR (section 18 de `radar`).

## Journal des modifications

- **1.8 (15/12/2026)** : texte de l'offre fondé sur la description d'usage (description complète fournie si elle existe) ; `match score` charge les descriptions fournies et rattache son rapport à la dernière exécution ; une description modifiée fait rescorer l'offre.
- **1.7 (14/12/2026)** : propriétaires des embeddings du profil préfixés par type (`summary`, `role:<n>`, `version:<id>`) (#104).
- **1.6 (11/12/2026)** : `cv.yaml` devient la source unique du parcours (#76) : `profile.yaml` ne garde que les attentes (rôles visés, compétences, préférences), `match` lit l'accroche et les missions de `cv.yaml` par le module commun `vigie.career`. Une version par intitulé de mission (intitulés alternatifs de la spec `cv` 1.10), meilleure version par mission avant la moyenne des `k` meilleures. `profile_hash` couvre aussi `cv_hash`. Explication par `id` de mission et de version. Profil envoyé au juge sans entreprises, clients ni dates.
- **1.5 (10/12/2026)** : mise à jour sur le code existant (0.8.10), sans changement de comportement voulu. Report des décisions des PR #25 à #37 et #90 : table de synonymes et contrôles du profil ; chemins relatifs au dossier courant ; troncature par la limite déclarée de chaque fournisseur (`Embedder.max_tokens`, 4 caractères par jeton : #86, #87) ; normalisation sémantique et poids provisoires (#82) ; règles des pénalités et du score lexical ; clé du score hybride ; cache des embeddings ; embeddings OpenRouter (`input_type`, sans `require_parameters`, dimensions 1 à 8192) ; étage LLM (filtre avant tri, réponses tronquées, budget de jetons `max_total_tokens_per_run`, panne = code 6, refus de paramètres : #77, chevrons neutralisés, profil sans entreprises ni dates) ; tables `llm_calls` et `embedding_calls`, clés des tables (#71) ; étiquettes indépendantes de la version du profil, `--import` répétable, import en code 0 malgré les erreurs, minimum de 10 étiquettes ; offres sous le seuil marquées notifiées ; `--dry-run` payant (#81) ; méthode de réglage et métriques de l'évaluation ; `score` et `explain`.
- **1.4 (01/12/2026)** : troisième fournisseur d'embeddings `openrouter` (Cohere Embed 5 Pro), comparé à Cohere Embed v4 sur Bedrock à dimension égale (1536) ; `dimensions` obligatoire pour OpenRouter ; section `evaluation` de la configuration documentée ; Mistral Large 4 retenu comme modèle de l'étage LLM dans `vigie-run` (configuration, pas code).
- **1.3 (01/12/2026)** : embeddings Bedrock limités à Cohere Embed v4, Titan Text Embeddings V2 et Cohere Embed Multilingual v3 n'étant plus disponibles dans `us-west-1` ; profil d'inférence `us.cohere.embed-v4:0`, permissions IAM correspondantes ; champs `embeddings.region` et `embeddings.dimensions` ; nom d'embedder incluant la dimension.
- **1.2 (27/11/2026)** : étage LLM via OpenRouter au lieu d'Anthropic ou Bedrock ; modèle choisi par la configuration, jamais écrit dans le code ; sortie structurée stricte avec `require_parameters`, `data_collection: "deny"`, suivi de l'usage ; secret `OPENROUTER_API_KEY` ; évaluation sur plusieurs modèles.
- **1.1 (25/11/2026)** : annotation par fichier CSV (export, tableur, import) et workflows d'annotation et d'évaluation dans `vigie-run`, pour annoter sans environnement de développement ; protection contre l'injection de formules ; aucun score dans le fichier à annoter.
- **1.0 (24/11/2026)** : version initiale.

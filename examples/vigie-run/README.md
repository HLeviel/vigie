# vigie-run : dépôt privé d'exécution de Vigie

Ce dossier est le **modèle** du dépôt privé `HLeviel/vigie-run`. Le dépôt public `HLeviel/vigie`
contient le code, sans aucun secret ni donnée réelle ; **l'exécution réelle** (vrais critères,
vraies entreprises ciblées, CV, secrets, état, logs) a lieu ici, dans un dépôt **privé** que tu crées
toi-même. Il ne contient pas de code Python : il installe une **version taguée** de Vigie puis
l'exécute.

```
vigie-run/                       # PRIVÉ
├── config/radar.yaml            # vrais critères et vraies entreprises ciblées
├── profile/profile.yaml         # vrai profil (module match ; modèle fictif fourni ici)
├── cv/                          # CV réel (utilisé plus tard par match et cv)
├── labels/                      # CSV annotés à importer (module match, voir la section 7)
├── .github/workflows/radar.yml  # copie de ce modèle
├── .github/workflows/match-label-export.yml   # module match : export du CSV à annoter
├── .github/workflows/match-label-import.yml   # module match : import des étiquettes
├── .github/workflows/match-eval.yml           # module match : rapport d'évaluation
├── .github/workflows/cv-make.yml              # module cv : CV adapté à une offre du digest
├── .github/workflows/cv-eval.yml              # module cv : rapport d'évaluation de la rédaction
└── README.md
```

> Ce modèle n'a pas pu être exécuté pour de vrai depuis l'environnement de développement (pas d'accès
> AWS, SMTP ni GitHub). Le premier lancement manuel (étape 6) sert à le valider.

## 1. Créer le dépôt privé

1. Sur GitHub, créer `vigie-run` en **privé**, sans fichier initial.
2. Y copier `config/radar.yaml` et `.github/workflows/radar.yml` de ce dossier.
3. Remplacer le contenu de `config/radar.yaml` par tes **vrais** critères (`searches`, `filters`) et tes
   **vraies** entreprises (`ats_companies`, avec le `token` de leur page carrières). Ce fichier est
   fourni par `--config` ; il ne doit jamais être commité dans le dépôt public.
   Pour le module `match`, copier aussi `profile/profile.yaml` (fictif) et le remplacer par tes vraies
   attentes (rôles visés, compétences, préférences) ; l'accroche et les missions viennent de
   `profile/cv.yaml` (section `cv` de la configuration, obligatoire quand `match` est activé, même si
   `cv.enabled` vaut `false`). `profile.yaml` ne contient plus ni `summary` ni `experiences` (refusés).
   `vigie match check` valide le tout sans appel réseau.
4. Activer *Secret scanning* et *Push protection* (Settings > Code security).

## 2. Bucket S3 d'état (privé, versionné, chiffré)

Les commandes utilisent des valeurs à remplacer : `<BUCKET>`, `<ACCOUNT_ID>`, `<REGION>`.

```bash
aws s3api create-bucket --bucket <BUCKET> --region <REGION> \
  --create-bucket-configuration LocationConstraint=<REGION>
aws s3api put-public-access-block --bucket <BUCKET> --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-versioning --bucket <BUCKET> --versioning-configuration Status=Enabled
aws s3api put-bucket-encryption --bucket <BUCKET> --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
```

L'objet est `radar.db` à la racine du bucket. Il contient les offres retenues : il reste privé.

## 3. Authentification AWS par OIDC (aucune clé AWS stockée)

Fournisseur OIDC GitHub (une fois par compte AWS ; passer l'étape s'il existe déjà) :

```bash
aws iam create-open-id-connect-provider \
  --url https://token.actions.githubusercontent.com --client-id-list sts.amazonaws.com
```

Politique de confiance du rôle (`trust.json`), **restreinte à `vigie-run` et à son environnement `radar`**.
GitHub met désormais les **identifiants numériques** du propriétaire et du dépôt dans le `sub` du jeton
(`repo:<propriétaire>@<id>/<dépôt>@<id>:environment:radar`) : la politique les exige, ce qui la rend aussi
insensible à un dépôt renommé ou recréé sous le même nom. Remplace `<OWNER_ID>` et `<REPO_ID>` par les
valeurs de ton compte et de ton dépôt (voir l'encadré « Trouver le `sub` réel » plus bas) :

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "arn:aws:iam::<ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub": "repo:HLeviel@<OWNER_ID>/vigie-run@<REPO_ID>:environment:radar"
      }
    }
  }]
}
```

Un job qui utilise un environnement reçoit un `sub` fondé sur l'environnement, pas sur la branche : la
restriction à `main` se fait donc **dans GitHub** (étape 4), sur l'environnement `radar`.

**Trouver le `sub` réel.** En cas d'erreur `Not authorized to perform sts:AssumeRoleWithWebIdentity`,
ajoute temporairement cette étape avant `configure-aws-credentials` (elle n'affiche que des
revendications, jamais le jeton) et compare le `sub` à `trust.json`, caractère par caractère :

```yaml
      - name: Debug OIDC (temporaire)
        run: |
          curl -sS -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
            "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=sts.amazonaws.com" \
          | python3 -c "
          import sys, json, base64
          p = json.load(sys.stdin)['value'].split('.')[1]
          p += '=' * (-len(p) % 4)
          c = json.loads(base64.urlsafe_b64decode(p))
          print(json.dumps({k: c.get(k) for k in ('sub', 'aud', 'repository', 'environment', 'ref')}, indent=1))
          "
```

Les identifiants numériques s'y trouvent (ex. `repo:HLeviel@13158585/vigie-run@1469974815:environment:radar`).
Dans les logs, GitHub remplace par `***` toute chaîne égale à la valeur d'un secret (le nom du dépôt
peut donc apparaître masqué si un secret porte le même nom) : c'est sans danger. Pour un dépôt plus
ancien dont le `sub` n'a pas d'identifiants (`repo:HLeviel/vigie-run:environment:radar`), utilise ce
format-là. Retire l'étape de debug une fois le rôle fonctionnel.

Politique de permissions (`state-access.json`), limitée à l'objet d'état et au préfixe des
descriptions fournies (`offres/`, voir la section 6 bis) :

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": ["arn:aws:s3:::<BUCKET>/radar.db", "arn:aws:s3:::<BUCKET>/offres/*"]
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::<BUCKET>",
      "Condition": {"StringLike": {"s3:prefix": ["radar.db", "offres/*"]}}
    }
  ]
}
```

`s3:ListBucket` (au-delà des deux actions habituelles) est nécessaire pour que S3 réponde « objet
absent » (404) à la première exécution au lieu de « accès refusé » (403) ; sans lui, une première
exécution est indiscernable d'une erreur d'accès, et Vigie s'arrête par prudence. Pour une offre
sans fichier dans `offres/`, un 403 serait compté comme une erreur de lecture (avertissement fixe,
l'exécution continue) : la condition `s3:prefix` du préfixe `offres/*` est **non vérifiée** sur un
bucket réel (issue `à-vérifier`).

```bash
aws iam create-role --role-name vigie-radar --assume-role-policy-document file://trust.json
aws iam put-role-policy --role-name vigie-radar --policy-name state-access \
  --policy-document file://state-access.json
```

### Module `match` : embeddings Bedrock (Cohere Embed v4)

Le fournisseur `bedrock` ne gère qu'**une famille de modèles : Cohere Embed v4** (multilingue, contexte de
128 000 jetons). Amazon Titan Text Embeddings V2 et Cohere Embed Multilingual v3 ne sont plus proposés dans
`us-west-1` : leur prise en charge est retirée du code. `vigie match check` refuse tout autre modèle et cite
les formes acceptées : `cohere.embed-v4` ou `cohere.embed-v4:0`, avec ou sans préfixe de profil d'inférence
(`us.`, `eu.`, `global.`). L'identifiant est toujours lu dans `match.embeddings.model`.

**Profil d'inférence** : d'après la documentation AWS, Embed v4 n'est appelable directement
(`cohere.embed-v4:0`) que dans peu de régions (`us-east-1`, `eu-west-1`, `ap-northeast-1`). Depuis
`us-west-1`, il faut le profil géographique `us.cohere.embed-v4:0`, qui répartit les appels entre
`us-east-1`, `us-east-2`, `us-west-1` et `us-west-2`. Configuration dans `config/radar.yaml` :

```yaml
match:
  embeddings:
    provider: bedrock
    model: "us.cohere.embed-v4:0"   # profil d'inférence ; `cohere.embed-v4:0` pour un appel direct
    region: us-west-1               # facultatif : défaut = région de la session AWS (celle du workflow)
    dimensions: 1024                # facultatif : 256, 512, 1024 ou 1536 (défaut du modèle : 1536)
```

`region` permet d'appeler Bedrock dans une autre région que le bucket S3 ; `dimensions` fixe la dimension
de sortie (256, 512, 1024 ou 1536 ; 1536 si absente, défaut du modèle). Changer de modèle ou de
dimension change le nom de l'embedder (`bedrock:<modèle>@<dimension>`) : les offres et le profil sont
réencodés, les anciens vecteurs restent en base.

**Permissions IAM** : un deuxième document donne `bedrock:InvokeModel` sur les **seuls** ARN utilisés,
jamais `*` (`bedrock-access.json`, à attacher au même rôle avec `put-role-policy`).

- *Avec* un profil d'inférence : l'ARN du **profil** **et** l'ARN du **modèle de fondation dans chaque
  région de destination** (ici les quatre régions du profil `us.`) :

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": [
        "arn:aws:bedrock:<REGION>:<COMPTE>:inference-profile/us.cohere.embed-v4:0",
        "arn:aws:bedrock:us-east-1::foundation-model/cohere.embed-v4:0",
        "arn:aws:bedrock:us-east-2::foundation-model/cohere.embed-v4:0",
        "arn:aws:bedrock:us-west-1::foundation-model/cohere.embed-v4:0",
        "arn:aws:bedrock:us-west-2::foundation-model/cohere.embed-v4:0"
      ]
    }
  ]
}
```

- *Sans* profil (appel direct dans une région qui le permet) : le seul ARN du modèle suffit,
  `arn:aws:bedrock:<REGION>::foundation-model/cohere.embed-v4:0`.

Ces ARN suivent la forme standard : non vérifiés sur ton compte. Les identifiants exacts (avec ou sans
`:0`) sont à reprendre tels que ta console Bedrock les affiche.

```bash
aws iam put-role-policy --role-name vigie-radar --policy-name bedrock-access \
  --policy-document file://bedrock-access.json
```

**Accès au modèle** : Embed v4 est un modèle tiers facturé via AWS Marketplace. Son activation se fait une
fois, depuis la console Bedrock, par un utilisateur administrateur ; le rôle de `vigie-run` ne reçoit
**aucune** permission Marketplace.

**Localisation des données** : avec le profil `us.`, le profil et les offres sont traités dans des régions
américaines. Pour les garder en Europe, utiliser `eu-west-1` avec `cohere.embed-v4:0` (appel direct), ou une
région européenne avec `eu.cohere.embed-v4:0`. Le choix reste dans la configuration de `vigie-run`.

### Module `match` : embeddings OpenRouter (comparer avec Bedrock)

Le fournisseur `openrouter` appelle `POST https://openrouter.ai/api/v1/embeddings` avec la **même clé**
`OPENROUTER_API_KEY` que l'étage LLM (section 8). Le modèle (identifiant `fournisseur/modèle` lu sur
openrouter.ai, liste des modèles d'embeddings : `GET https://openrouter.ai/api/v1/embeddings/models`) et la
**dimension** viennent de la configuration, jamais du code. La dimension est **obligatoire** : elle doit être
connue avant le premier appel, et chaque vecteur reçu est contrôlé.

```yaml
match:
  embeddings:                       # modèle principal (ici Bedrock)
    provider: bedrock
    model: "us.cohere.embed-v4:0"
  evaluation:
    candidates:                     # comparés par `match-eval` (une variante `emb:…` chacun)
      - provider: openrouter
        model: "<fournisseur>/<modèle>"
        dimensions: 1536
```

Chaque requête envoie `model`, `input`, `dimensions`, `encoding_format: "float"`, `input_type`
(`search_query` pour le profil, `search_document` pour les offres) et `provider.data_collection: "deny"`.
`provider.require_parameters` n'est **pas** envoyé : la fiche de certains modèles d'embeddings n'annonce aucun
paramètre pris en charge, et l'exiger exclurait tous les fournisseurs. Le nom de l'embedder est
`openrouter:<modèle>@<dimension>` : changer de modèle ou de dimension réencode les offres et le profil.

**Ce qui part chez OpenRouter, puis chez le fournisseur du modèle** : le texte de ton profil (résumé, rôles,
expériences) et celui des offres plongées. Comme pour l'étage LLM, vérifie les réglages de confidentialité de
ton compte OpenRouter : `data_collection: "deny"` ne les remplace pas.

**Cohere Embed 5 Pro via OpenRouter** (`cohere/embed-5-pro`) est le candidat de la comparaison voulue par la spec :
Cohere Embed v4 (Bedrock) contre Cohere Embed 5 Pro (OpenRouter), **tous deux en 1536 dimensions**, pour que seul
le modèle (et son fournisseur) diffère. Le texte du profil et des offres transite par OpenRouter **puis par
Cohere**, et Embed 5 Pro n'est **pas disponible avec le routage européen d'OpenRouter**. La clé est exigée par
`vigie match check` dès qu'un embedder (principal ou candidat) vaut `openrouter`.

**Jetons facturés** : l'usage renvoyé par l'API (jetons d'entrée) est enregistré **par appel**
(table `embedding_calls`, sans aucun texte) et totalisé dans le rapport d'exécution : ligne de la console
`embeddings facturés : appels=… textes=… jetons=…` et ligne `match:embeddings` du pied du digest. Le rapport
`match-eval` donne les jetons d'entrée de chaque variante d'embeddings. Le tarif n'est pas calculé.

> Jamais exécuté contre le vrai service. Non documentés ou non vérifiés : la dimension par défaut du modèle, les
> dimensions acceptées (la fiche OpenRouter indiquerait 256 à 2048 pour Embed 5 Pro), la taille maximale d'un lot
> (96 textes par requête par défaut, 64 envoyés à la fois) et le code HTTP exact d'un refus de paramètre. En cas de refus, le message nomme les
> paramètres envoyés (`dimensions`, `input_type`, `provider.data_collection=deny`), jamais un texte.

## 4. Environnement GitHub « radar » (dans `vigie-run`)

Settings > Environments > New environment : `radar`.

- **Deployment branches and tags** : « Selected branches », uniquement `main`.
- **Variables** (non secrètes) : `AWS_ROLE_ARN` (ARN du rôle `vigie-radar`) et `AWS_REGION`.
- **Secrets** de l'environnement (pas en secrets de dépôt) :

| Secret | Contenu |
|---|---|
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Clés Adzuna |
| `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD`, `IMAP_FOLDER` | Boîte des alertes (mot de passe d'application) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `DIGEST_TO` | Envoi du digest (`DIGEST_TO` : une ou plusieurs adresses séparées par des virgules) |
| `VIGIE_STATE_BUCKET` | Nom du bucket |
| `OPENROUTER_API_KEY` | Clé OpenRouter, **seulement** pour l'étage LLM du module `match` (section 8) |

Il n'y a **pas** de secret pour la configuration : `config/radar.yaml` est un fichier du dépôt privé.

## 5. Choisir la version de Vigie

Le workflow installe Vigie depuis un **tag** du dépôt public, fixé par `VIGIE_REF` en tête de
`radar.yml` (jamais `main`) :

```yaml
env:
  VIGIE_REF: v0.8.22
```

Seules les deux dernières releases restent installables : `cleanup-releases.yml` du dépôt public supprime les autres avec leur tag (spec radar 1.6, section 14). Mettre à jour Vigie, c'est changer cette ligne (à la main, ou avec Renovate configuré dans `vigie-run`).
Les tags peuvent être déplacés : pour une garantie plus forte, remplace le tag par le SHA du commit
(`@<sha>`).

## 6. Premier lancement

Actions > radar > Run workflow. Le journal ne montre que des compteurs. La première exécution crée
`radar.db` dans le bucket. La planification (`schedule`, 05:17 UTC) est déjà dans le modèle : elle
s'exécute une fois ce dépôt prêt ; avant que les secrets existent, `check` échoue tôt et rien n'est
collecté.

## 6 bis. Compléter une offre par sa description complète

Les sources ne donnent souvent qu'un extrait de l'offre. Vigie ne va jamais chercher la page
d'origine : il **lit** la description complète que tu déposes toi-même, ce qui améliore le scoring
(`match`) et le choix des accomplissements du CV (`cv`). Un fichier de moins de 300 caractères, de
plus de 100 Ko ou qui n'est pas de l'UTF-8 est ignoré.

1. Le digest indique, pour chaque offre, « description complète » ou « extrait seulement · fichier :
   `<clé>.md` » (la clé vient de l'`uid` de l'offre : `email:linkedin:4012345678` donne
   `email_linkedin_4012345678.md`).
2. Dans `vigie-run`, interface web de GitHub : **Add file > Upload files**, dépose le fichier dans le
   dossier `offres/` de la branche `main`, sous exactement ce nom. Texte brut ou Markdown, UTF-8.
3. Le workflow `offres-sync.yml` (déclenché par ce dépôt, ou à la main) copie le fichier dans
   `s3://<bucket>/offres/` (chiffrement SSE-S3), remplace la version précédente, puis lance
   `vigie match score` si `match` est activé. Aucun nom de fichier ni contenu n'apparaît dans les
   journaux.
4. À l'exécution suivante (`radar run` ou `radar notify`), Vigie charge la description : une offre
   dont la description change est rescorée, les embeddings se recalculent par l'empreinte du texte.

Copie `.github/workflows/offres-sync.yml` du modèle dans `vigie-run`, comme les autres workflows, et
vérifie que la politique IAM de la section 3 couvre `offres/*`.

## 6 ter. Commandes séparées

`vigie radar run` enchaîne la collecte, le chargement des descriptions fournies, le scoring et
l'envoi du digest dans un seul processus et un seul aller-retour de l'état S3. Pour insérer un
traitement propre à `vigie-run` entre la collecte et le scoring, remplace l'étape `run` par :

```bash
vigie radar collect --config config/radar.yaml   # collecte, dédoublonnage, filtres, stockage
# ... ton traitement privé ...
vigie match score --config config/radar.yaml     # scoring
vigie radar notify --config config/radar.yaml    # descriptions, digest, envoi, marquage
```

Chaque commande lit et réécrit elle-même l'état S3. `vigie radar export --output offres.jsonl`
écrit, pour les offres nouvelles de la dernière exécution et sans description complète, un fichier
JSON Lines (`uid`, `source`, `url`, `key`, `has_full_description`), sans titre ni description.

## 7. Annoter sans environnement de développement (module `match`)

Annoter des offres sert à mesurer la qualité du classement (objectif : **150 offres annotées au
moins, dont 30 pertinentes**). Tout se fait depuis GitHub et un tableur, sans rien installer. Prérequis :
copier les trois workflows `match-*.yml` dans `.github/workflows/` de `vigie-run`, avoir une section
`match:` dans `config/radar.yaml` (avec `profile/profile.yaml`) et le même environnement `radar` que
pour `radar.yml` (mêmes secrets et mêmes variables). Ces workflows lisent (et, pour l'import et
l'évaluation, réécrivent) l'état S3 comme `radar run`, avec le même `concurrency`.

1. **Exporter.** Actions > `match-label-export` > Run workflow (champ `n`, 50 par défaut). Le run dépose
   `labels-AAAA-MM-JJ.csv` en **artefact** (conservé 1 jour, visible des seuls collaborateurs de ce
   dépôt privé) : télécharge-le depuis la page du run et décompresse l'archive.
2. **Annoter dans un tableur** (Excel, LibreOffice, Numbers, Google Sheets). Le fichier est en UTF-8
   avec séparateur `;` : il s'ouvre directement dans Excel en français. Renseigne uniquement la colonne
   `label` : `p` ou `pertinent`, `m` ou `peut-etre`, `n` ou `non` (sans casse ni accents) ; une cellule
   vide veut dire « non annotée ». Les offres sont dans un ordre aléatoire et **sans score ni rang**,
   pour ne pas t'influencer. Modifier une autre colonne n'a aucun effet. Enregistre en CSV (UTF-8).
3. **Importer.** Dépose le fichier annoté dans le dossier `labels/` du dépôt, sur la branche `main`
   (interface web : *Add file > Upload files*). Le workflow `match-label-import` se lance seul : il
   importe **tous** les fichiers `labels/*.csv` (le nom le plus tardif l'emporte en cas de conflit),
   renvoie l'état vers S3 et n'affiche que des compteurs : lignes lues, annotées, ignorées, en
   erreur (avec le numéro de ligne et le motif, jamais le contenu). Une ligne en erreur n'empêche pas
   l'import des autres. Les fichiers déjà importés sont rejoués à chaque dépôt : leurs étiquettes
   écrasent celles posées autrement entre-temps.
4. **Évaluer.** Actions > `match-eval` > Run workflow : le rapport (Markdown + SVG) est déposé en
   artefact (7 jours). Il ne contient que des agrégats : copie-le dans `docs/eval/` du dépôt public.
   Pour un modèle d'embedding `local`, coche « Installer le modèle local » (installation volumineuse,
   non vérifiée) ; pour `bedrock`, le rôle IAM doit autoriser `bedrock:InvokeModel` sur le modèle (voir
   la section 3).

Les CSV et les artefacts contiennent des offres réelles : ne les commite jamais dans le dépôt public.
Annotations conservées : elles ne dépendent pas de la version du profil ; réannote seulement à la
demande (`vigie match label --relabel --export …`).

## 8. Étage LLM du module `match` (OpenRouter)

Après le score hybride, un LLM peut réévaluer les `N` meilleures offres (note de 0 à 100,
recommandation `postuler`, `à voir` ou `passer`, points forts, écarts, risques). Il passe par
**OpenRouter** : une seule clé pour tous les modèles, et le modèle se choisit **dans la
configuration**, sans toucher au code.

1. Créer un compte OpenRouter, une clé d'API et provisionner des crédits ; ajouter la clé comme
   **secret de l'environnement `radar`** sous le nom `OPENROUTER_API_KEY` (comme les autres secrets,
   section 4). `radar.yml` ne l'expose qu'à l'étape `vigie radar run`, `match-eval.yml` qu'à l'évaluation.
2. Dans `config/radar.yaml`, choisir le modèle (identifiant OpenRouter `fournisseur/modèle`, à lire
   sur openrouter.ai) et activer l'étage. Aucun modèle n'est imposé :

```yaml
match:
  llm:
    enabled: true
    model: "<fournisseur>/<modèle>"   # modifiable à tout moment
    temperature: 0
    max_tokens: 3000                   # par appel (800 a coupé toutes les réponses de Mistral Large 4)
    top_n: 10                          # offres réévaluées par exécution
    max_calls_per_run: 15              # budget d'appels (nouvelles tentatives comprises)
    max_total_tokens_per_run: 60000    # budget de jetons (entrée + sortie)
```

3. **Changer de modèle** : modifier `match.llm.model` ici, dans `vigie-run`, sans aucune PR dans le dépôt
   public. Le cache des évaluations inclut l'identifiant du modèle : les offres encore à notifier sont
   réévaluées avec le nouveau modèle, les anciens scores restent en base pour comparaison.

**Ce qui part chez OpenRouter, puis chez le fournisseur du modèle** : une version nettoyée de ton
profil (résumé, rôles cibles, compétences, titres, descriptions et compétences des expériences, préférences ;
**sans noms d'entreprise ni dates**) et, pour chaque offre évaluée, son titre, son entreprise, son lieu, son
contrat, son salaire et sa description (nettoyée, bornée à 6 000 caractères). Pas de lien, pas d'identifiant,
pas de coordonnées. Chaque requête demande `provider.data_collection: "deny"` (exclut les fournisseurs
qui conservent ou réutilisent les données) et `provider.require_parameters: true` (n'utilise qu'un
fournisseur qui respecte le schéma de sortie). **Vérifie aussi les réglages de confidentialité de ton
compte OpenRouter avant d'activer l'étage** : cette option ne les remplace pas.

**Réponses tronquées** : si le modèle atteint `max_tokens` avant d'avoir fini son JSON (modèle bavard ou qui
raisonne), la réponse est rejetée **sans nouvel essai** et l'offre garde son score hybride. La console de
`radar run` et le rapport `match-eval` le disent (« dont N tronquée(s) ») ; il faut alors augmenter
`match.llm.max_tokens`. Une variante `hybrid+llm` sans aucune évaluation valide est signalée comme
identique à `hybrid`. Observé en réel : `max_tokens: 800` a coupé les 10 réponses de Mistral Large 4.

**Coût et limites** : chaque offre évaluée coûte un appel (deux au plus avec la nouvelle tentative). Le budget
d'appels et de jetons arrête l'étage proprement (message « budget atteint », les offres restantes gardent
leur score hybride). Le rapport d'exécution et le pied du digest ne contiennent que des compteurs
(candidates, évaluées, en cache, invalides, appels, jetons). Le tarif d'un modèle n'est pas calculé : il se lit
chez OpenRouter.

**En cas de panne** (clé refusée, crédits épuisés, modèle qui ne gère pas la sortie structurée stricte ou
`data_collection: "deny"`, réseau) : l'étage est ignoré pour l'exécution, les offres restent triées par score
hybride, le digest part avec une mention, et `radar run` sort en **code 6**. Le message de la console nomme
la cause (code HTTP et paramètres exigés), jamais une offre. Avec un autre modèle, relancer.

> Cet étage n'a jamais été exécuté contre le vrai service : la forme des requêtes et des réponses suit la
> documentation d'OpenRouter, mais le code HTTP renvoyé quand aucun fournisseur ne convient n'y est pas
> précisé. Ne l'active par défaut que si l'évaluation (`match-eval.yml`, au moins deux modèles via
> `match.evaluation.llm_models`) montre un gain de `hybrid+llm` sur `hybrid`.

## 9. CV adapté à une offre (module `cv`)

1. Copier le fichier `cv-make.yml` dans `.github/workflows/` de `vigie-run` ; `config/radar.yaml` a
   une section `cv` (voir `config/cv.example.yaml` du dépôt public pour le CV de référence).
2. Dans le digest, l'`uid` de l'offre est écrit en petit sous chaque offre : le copier.
3. Actions > `cv-make` > Run workflow, coller l'`uid`. « Sans LLM » produit la sélection de base
   (textes du CV à l'identique) ; sinon la rédaction passe par OpenRouter (`cv.llm.enabled: true`,
   modèle dans `cv.llm.model`, secret `OPENROUTER_API_KEY` de l'environnement « radar », section 8).
4. Télécharger l'artefact `cv` (PDF, Markdown, `brouillon.json`, `rapport.json`, et sans LLM `contexte.json` : le contexte complet,
   non tronqué, que le LLM recevrait), conservé 1 jour,
   visible des seuls collaborateurs du dépôt privé. Les journaux ne montrent que des compteurs.

Intitulés multiples (spec cv 1.10) : dans `profile/cv.yaml`, un accomplissement peut avoir, en plus de
son `title` (par défaut, obligatoire) et de `title_en` (facultatif), des `alt_titles` facultatifs :

```yaml
    title: "Moteur de recherche documentaire RAG"
    title_en: "RAG document search engine"
    alt_titles:
      - id: ach.alpha-rag.t-assistant        # unique dans tout le fichier ; préfixer par l'id de l'accomplissement
        text: "Assistant IA pour la documentation technique"
        text_en: "AI assistant for technical documentation"   # facultatif
```

Le LLM choisit l'un de ces intitulés selon l'offre ; il n'en écrit jamais. **Chaque intitulé doit être
vrai** : ce sont des façons différentes de nommer le même accomplissement, pas des variantes
embellies. Sans LLM, c'est l'intitulé par défaut qui s'applique.

Évaluation (spec cv, section 13) : copier aussi `cv-eval.yml`, puis Actions > `cv-eval` > Run workflow.
Il exécute `vigie cv eval` (sans entrée : les variantes et les modèles viennent de `config/radar.yaml`)
et dépose le rapport (agrégats seulement, 7 jours) dans l'artefact `rapport-evaluation-cv`, à copier
dans `docs/eval/` du dépôt public. `OPENROUTER_API_KEY` n'est exposée qu'à cette étape. Les modèles
comparés à la sélection sans LLM se listent dans `cv.evaluation.models` (au moins deux). Le jeu de
données est fictif et fourni par Vigie (jamais votre `cv.yaml` ni vos offres). Un critère bloquant non
respecté (compétence inventée, chiffre modifié, consigne adverse reprise, échec de rédaction : une
réponse tronquée n'est jamais remplacée par un repli) rend le job rouge, le rapport est déposé quand
même.

Le job a un délai de 180 minutes (`timeout-minutes`) : un run réel avec 2 modèles a pris 55 minutes
(rapport du 10/12/2026) ; prévoir davantage avec plus de modèles.

Le job n'échoue pas pour le code de sortie 6 (CV produit avec au moins une substitution par le texte
du CV ou un retrait pour débordement) : le détail est dans `rapport.json`. L'état S3 est lu seulement ;
la ligne `cv_runs` n'est donc pas conservée.

## Repli sans S3

Si le bucket n'est pas encore en place, `radar-state-in-repo.yml.example` (même dossier) commite
`state/radar.db` dans `vigie-run` à la fin de chaque exécution. Le workflow reçoit alors
`contents: write`, ce qu'il ne faut accorder que dans ce cas ; à renommer en `radar.yml` à la place
du modèle S3, puis à abandonner dès que S3 est prêt (copier `state/radar.db` vers le bucket).

## Si un secret fuite

Révoquer et régénérer la clé chez le fournisseur **avant** de nettoyer l'historique.

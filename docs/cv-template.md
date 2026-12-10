# Gabarit complet du CV et de la lettre (contrat 1)

Ce document décrit le contrat d'un gabarit Typst personnalisé (niveau 2, section 8 de la spec
[`docs/specs/cv.md`](specs/cv.md), version 1.8). Version du contrat : **1**.

Commencer par copier les gabarits de référence, qui respectent le contrat :

```bash
uv run vigie cv template --output templates/
```

puis les déclarer dans `config/radar.yaml` (chemins relatifs au dossier courant, comme `cv.source`) :

```yaml
cv:
  template: templates/cv.typ
  letter_template: templates/letter.typ   # facultatif
  fonts_dir: templates/fonts              # facultatif
```

Sans réglage, le gabarit livré s'applique. Un gabarit non conforme est **refusé**, sans repli
silencieux sur le gabarit livré.

## Règles

1. Déclarer la version du contrat, à la racine du fichier : `#let vigie-template-contract = "1"`.
   Une autre valeur, ou l'absence de déclaration, est refusée avec un message qui nomme la version
   attendue.
2. Lire toutes les données dans `sys.inputs.data` (JSON : `#let data = json(bytes(sys.inputs.data))`)
   et ne contenir aucun texte du CV. Ne jamais construire de code Typst à partir des données.
3. Gérer les quatre modes `data.mode` : `full`, `page1`, `measure`, `draft`.
4. Émettre, sous l'étiquette `<m>`, les marques décrites plus bas.
5. Garder chaque accomplissement insécable (`breakable: false`) et commencer la page 2 par un saut
   de page.
6. Ne lire aucun autre fichier que ceux du dossier du gabarit : la racine Typst est ce dossier.
7. Une colonne, texte sélectionnable, ni tableau de mise en page ni image : la lisibilité par les
   ATS relève de l'auteur du gabarit. `vigie cv check` signale seulement un PDF dont le texte
   extrait est vide ou dans un ordre différent de celui des données.

Les polices sont celles que Typst embarque et celles de `cv.fonts_dir` ; les polices du système ne
sont jamais utilisées, pour que le rendu soit identique en local et dans GitHub Actions.

## Modes

| Mode | Rôle | Contenu attendu |
|---|---|---|
| `full` | CV complet, autant de pages que nécessaire | page 1, saut de page, page 2 (tous les accomplissements de `data.achievements`) ; marque `page1-end` |
| `page1` | contrôle de débordement | page 1 seule ; marque `page1-end` |
| `measure` | mesure, rien à l'écran | marques `part` et `budget` seulement |
| `draft` | CV adapté | page 1, saut de page, page 2 en sections (`data.sections`) ; marques `page1-end`, `placed`, `end` |

## Marques

Chaque marque est une `metadata` portant l'étiquette `<m>`. Les hauteurs sont en points.

| `kind` | Mode | Champs | Sens |
|---|---|---|---|
| `part` | `measure` | `key` (texte), `height-pt` | hauteur de chaque entrée de `data.parts`, mesurée seule dans la largeur de la page ; une partie qui n'est pas la ligne de titre compte l'espace qui la précède |
| `budget` | `measure` | `activities-pt`, `body-pt`, `gap-pt`, `part-gap-pt`, `title-pt`, `line-pt` | place des activités (titre compris), hauteur utile d'une page, espace entre deux accomplissements, espace entre deux parties, hauteur d'un titre de section (espaces compris), hauteur d'une ligne de corps |
| `page1-end` | `full`, `page1`, `draft` | `page` (entier ≥ 1) ; `overflow-pt` (facultatif, nombre ≥ 0) | page où se termine la page 1 (`1` si elle tient) ; `overflow-pt` : hauteur en excès, en points (0 si elle tient), dont Vigie déduit le nombre de lignes en trop (`lignes_en_trop.page1` de l'outil de vérification) ; sans lui, une page 1 qui déborde compte pour 1 ligne |
| `placed` | `draft` | `id`, `page` | page où chaque accomplissement de `data.sections` est placé (une marque par accomplissement) |
| `end` | `draft` | `pages`, `free-pt` | nombre total de pages et place libre sous le dernier bloc. Elle ne doit jamais créer de page supplémentaire |

`vigie cv check` exige : une seule marque `budget`, une seule `page1-end`, une seule `end`, une
marque `part` par entrée de `data.parts`, une marque `placed` par accomplissement, et des champs
numériques.

## Données (`sys.inputs.data`)

| Clé | Contenu |
|---|---|
| `mode`, `lang` | mode et langue (`fr` ou `en`) |
| `labels` | libellés de la langue : `experience`, `career`, `skills`, `education`, `certifications`, `languages`, `achievements`, `key`, `others`, `activities` (titres de section surchargés par `cv.theme.section_titles`) |
| `theme` | `font`, `heading_font` (peut être `null`), `size_pt`, `accent`, `margins_mm.{x,y}`, `spacing.{block_pt,part_pt,section_above_pt,section_below_pt}`, `section_titles` |
| `identity` | `name`, `contact` : liste de `{text, url}` (`url` est `null` sauf pour les liens) |
| `headline`, `summary` | titre et phrases d'accroche |
| `experience` | lignes d'expérience (textes) |
| `career` | emplois : `title`, `employer`, `location`, `period`, `description`, `bold`, `segments` (liste de `{text, bold}`) |
| `skills` | groupes : `name`, `items` |
| `education`, `certifications` | `degree`, `school`, `year` / `name`, `year` (`year` est `null` si non renseignée) |
| `languages` | `name`, `level` |
| `activities` | textes |
| `achievements` | mode `full` : accomplissements `id`, `title`, `client`, `dates`, `summary`, `bullets` (`id`, `text`) |
| `sections` | mode `draft` : `title`, `items` (accomplissements comme ci-dessus) |
| `parts` | mode `measure` : parties à mesurer `key`, `kind` (`title`, `summary`, `bullet`), `title`, `client`, `dates`, `body` |

Les mises en gras de la page 1 arrivent en données (`career[].bold`, `career[].segments`), jamais
par du balisage dans le texte.

## Gabarit de la lettre

Même déclaration de contrat, mêmes règles de lecture. Données de `sys.inputs.data` : `lang`, `font`
(police du thème), `name`, `contact` (liste de `{text, url}`), `dateline`, `company` (peut être
`null`), `subject`, `salutation`, `paragraphs` (liste de textes), `closing`. Aucune marque n'est
exigée ; `vigie cv check` compile la lettre sur un CV fictif et refuse un PDF sans texte.

## Contrôles de `vigie cv check`

Quand `cv.template` ou `cv.letter_template` est réglé :

- le gabarit est compilé sur le CV fictif livré, puis sur le vrai `cv.yaml`, dans les quatre modes ;
- la présence et la forme de chaque marque sont vérifiées ;
- les messages de Typst ne sont repris que pour le CV fictif (ils pourraient citer le vrai CV) ;
- la clé du cache de mesure est l'empreinte du gabarit choisi, du thème et des polices de
  `fonts_dir` : changer l'un d'eux recalcule les mesures.

// Gabarit du CV (spec cv, section 8). Version = empreinte de ce fichier (voir render.py).
//
// Toutes les données arrivent en JSON par `sys.inputs.data` : jamais de texte concaténé dans le
// code Typst, donc un caractère spécial (`#`, `*`, `$`...) d'une offre ou d'un nom de client ne
// peut ni casser ni modifier ce gabarit. Mise en page lisible par les ATS : une colonne, texte
// sélectionnable, ni tableau de mise en page ni image, titres de section standards.
//
// Modes : `full` (CV complet, autant de pages que nécessaire), `page1` (page 1 seule, contrôle de
// débordement), `measure` (rien à l'écran : mesure des lignes de chaque accomplissement), `draft`
// (CV adapté : page 1, saut de page, page 2 en sections ; marque la page de chaque accomplissement).
// Les mises en gras de la page 1 arrivent en données (`job.bold`, `job.segments`), jamais en
// balisage dans le texte.
// Contrat de gabarit (docs/cv-template.md) : version déclarée, vérifiée avant toute compilation.
#let vigie-template-contract = "1"
#let data = json(bytes(sys.inputs.data))

// Thème (niveau 1, spec cv section 8) : les valeurs viennent des données, jamais du code Typst.
#let theme = data.theme
#let margin-x = theme.margins_mm.x * 1mm
#let margin-y = theme.margins_mm.y * 1mm
#let block-gap = theme.spacing.block_pt * 1pt // espace entre deux accomplissements
#let part-gap = theme.spacing.part_pt * 1pt // espace entre deux parties d'un accomplissement
#let section-above = theme.spacing.section_above_pt * 1pt
#let section-below = theme.spacing.section_below_pt * 1pt
#let body-size = theme.size_pt * 1pt
#let accent = rgb(theme.accent)
#let heading-font = if theme.heading_font != none { theme.heading_font } else { theme.font }

#set page(paper: "a4", margin: (x: margin-x, y: margin-y))
#set text(font: theme.font, size: body-size, lang: data.lang, hyphenate: false)
#set par(leading: 0.55em, justify: false, spacing: 0.55em)
#set heading(numbering: none)

#show heading.where(level: 1): it => block(above: section-above, below: section-below, sticky: true)[
  #text(font: heading-font, size: body-size * 1.1, weight: "bold", fill: accent)[#upper(it.body)]
  #v(-0.2em)
  #line(length: 100%, stroke: 0.4pt + accent)
]

#let section(title) = heading(level: 1)[#title]

// Un accomplissement : ligne de titre (titre en gras, « / Client », dates), résumé, puces. Chaque
// partie est un bloc ; la hauteur de l'accomplissement est la somme des hauteurs des parties
// affichées, plus `part-gap` avant chaque partie qui suit la première (mesure par partie).
#let title-part(item) = {
  text(weight: "bold")[#item.title]
  if item.client != none { [ \/ #item.client] }
  [ (#item.dates)]
}
#let summary-part(body) = [#body]
#let bullet-part(body) = {
  set par(hanging-indent: 0.9em)
  [•~#body]
}
#let part-body(part) = if part.kind == "title" { title-part(part) } else if part.kind == "summary" {
  summary-part(part.body)
} else { bullet-part(part.body) }
#let part-block(body) = block(width: 100%, above: 0pt, below: 0pt, body)

// `mark` : pose, en fin de bloc, la page où le bloc a été placé (mode `draft` seulement ; jamais
// dans la mesure, qui ne doit pas dépendre d'un emplacement). Le bloc entier est insécable : la
// ligne de titre n'est jamais séparée de la suite par un saut de page.
#let achievement(item, mark: false) = block(width: 100%, breakable: false, below: block-gap)[
  #stack(
    dir: ttb,
    spacing: part-gap,
    part-block(title-part(item)),
    part-block(summary-part(item.summary)),
    ..item.bullets.map(b => part-block(bullet-part(b.text))),
  )#if mark {
    context [#metadata((kind: "placed", id: item.id, page: here().page())) <m>]
  }
]

#let described(segments) = segments.map(s => if s.bold { text(weight: "bold", s.text) } else { s.text }).join()

// En-tête : un élément (e-mail, téléphone, lieu, lien) ne se coupe jamais ; le retour à la ligne
// se fait entre deux éléments. La cible d'un lien est l'URL complète, le texte la forme courte.
#let contact-line(items) = {
  for (index, item) in items.enumerate() {
    let shown = if item.url != none { link(item.url)[#item.text] } else { [#item.text] }
    box[#shown#if index < items.len() - 1 [~·]]
    if index < items.len() - 1 [ ]
  }
}

// Activités : une ligne séparée par « · », chaque élément insécable ; le retour à la ligne se fait
// entre deux éléments. Dernière section du CV, juste après le dernier accomplissement.
#let activities-block() = {
  section(data.labels.activities)
  for (index, item) in data.activities.enumerate() {
    box[#item#if index < data.activities.len() - 1 [~·]]
    if index < data.activities.len() - 1 [ ]
  }
}

// --- page 1 : parcours figé -------------------------------------------------------------------

#let page1() = {
  text(font: heading-font, size: body-size * 2, weight: "bold")[#data.identity.name]
  linebreak()
  text(size: body-size * 1.2)[#data.headline]
  if data.identity.contact.len() > 0 {
    linebreak()
    contact-line(data.identity.contact)
  }
  if data.summary.len() > 0 {
    v(0.4em)
    data.summary.join(" ")
  }
  if data.experience.len() > 0 {
    section(data.labels.experience)
    for line in data.experience [
      #line \
    ]
  }
  section(data.labels.career)
  for job in data.career {
    block(width: 100%, breakable: false, below: 0.6em)[
      #text(weight: "bold")[#job.title] — #if job.bold [#text(weight: "bold")[#job.employer]] else [#job.employer]#if job.location != none [, #job.location]
      #h(1fr) #job.period
      #if job.segments.len() > 0 [ \ #described(job.segments)]
    ]
  }
  if data.skills.len() > 0 {
    section(data.labels.skills)
    for group in data.skills [
      #text(weight: "bold")[#group.name] : #group.items.join(", ") \
    ]
  }
  if data.education.len() > 0 {
    section(data.labels.education)
    for item in data.education [
      #item.degree — #item.school#if item.year != none [, #item.year] \
    ]
  }
  if data.certifications.len() > 0 {
    section(data.labels.certifications)
    for item in data.certifications [
      #item.name#if item.year != none [, #item.year] \
    ]
  }
  if data.languages.len() > 0 {
    section(data.labels.languages)
    data.languages.map(l => l.name + " (" + l.level + ")").join(", ")
  }
}

// --- page 2 : accomplissements ------------------------------------------------------------------

#let page2() = {
  section(data.labels.achievements)
  for item in data.achievements { achievement(item) }
  if data.activities.len() > 0 { activities-block() }
}

// Mode `draft` : une ou deux sections (titre, accomplissements) ; la marque `end` donne le nombre
// de pages et la place libre sous le dernier bloc, en points.
#let page2-draft() = {
  for part in data.sections {
    section(part.title)
    for item in part.items { achievement(item, mark: true) }
  }
  if data.activities.len() > 0 { activities-block() }
  context [#metadata((
    kind: "end",
    pages: counter(page).final().first(),
    free-pt: (page.height - margin-y - here().position().y) / 1pt,
  )) <m>]
}

// --- mesure ----------------------------------------------------------------------------------------

// Tout est mesuré en points (spec 1.2, section 3) : hauteur de chaque bloc (sans l'espacement qui
// le suit), espacement entre blocs, hauteur d'un titre de section (espacements compris), hauteur
// disponible de la page 2, hauteur d'une ligne de corps. Python en déduit les lignes (affichage).
#let measure-all() = layout(size => context {
  // Hauteur d'une ligne de corps : écart entre un bloc de deux lignes et un bloc d'une ligne,
  // dans la largeur réelle de la page (interligne compris).
  let probe(body) = measure(block(width: size.width)[#body]).height
  let line = probe[A \ B] - probe[A]
  // Une partie (ligne de titre, résumé, puce) est mesurée seule : sa hauteur compte l'espace qui la
  // précède dans l'accomplissement (sauf la ligne de titre, première partie).
  for part in data.parts {
    let height = measure(part-block(part-body(part)), width: size.width).height
    let total = if part.kind == "title" { height } else { height + part-gap }
    [#metadata((kind: "part", key: part.key, height-pt: total / 1pt)) <m>]
  }
  let title-height = measure(section("X"), width: size.width).height + section-above + section-below
  // Place des activités (titre compris), déduite du budget de la page 2 avant toute sélection.
  let activities-height = if data.activities.len() > 0 {
    measure(activities-block(), width: size.width).height + section-above
  } else { 0pt }
  [#metadata((
    kind: "budget",
    activities-pt: activities-height / 1pt,
    body-pt: (page.height - 2 * margin-y) / 1pt,
    gap-pt: block-gap / 1pt,
    part-gap-pt: part-gap / 1pt,
    title-pt: title-height / 1pt,
    line-pt: line / 1pt,
  )) <m>]
})

#if data.mode == "measure" {
  measure-all()
} else {
  page1()
  // `overflow-pt` (facultatif, contrat 1) : hauteur de la page 1 en excès, en points (0 si elle
  // tient). Mesurée sur le contenu entier, sans saut de page : un bloc insécable repoussé ne gonfle
  // pas l'excès.
  context [#metadata((
    kind: "page1-end",
    page: here().page(),
    overflow-pt: calc.max(
      0,
      (
        measure(page1(), width: page.width - 2 * margin-x).height - (page.height - 2 * margin-y)
      ) / 1pt,
    ),
  )) <m>]
  if data.mode == "full" {
    pagebreak()
    page2()
  } else if data.mode == "draft" {
    pagebreak()
    page2-draft()
  }
}

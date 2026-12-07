// Gabarit du CV (spec cv, section 8). Version = empreinte de ce fichier (voir render.py).
//
// Toutes les données arrivent en JSON par `sys.inputs.data` : jamais de texte concaténé dans le
// code Typst, donc un caractère spécial (`#`, `*`, `$`...) d'une offre ou d'un nom de client ne
// peut ni casser ni modifier ce gabarit. Mise en page lisible par les ATS : une colonne, texte
// sélectionnable, ni tableau de mise en page ni image, titres de section standards.
//
// Modes : `full` (CV complet, autant de pages que nécessaire), `page1` (page 1 seule, contrôle de
// débordement), `measure` (rien à l'écran : mesure des lignes de chaque accomplissement).
#let data = json(bytes(sys.inputs.data))

#let margin-x = 18mm
#let margin-y = 14mm
#let block-gap = 8pt // espace sous un accomplissement (compté dans ses lignes)
#let section-above = 9pt
#let section-below = 4pt

#set page(paper: "a4", margin: (x: margin-x, y: margin-y))
#set text(font: "Libertinus Serif", size: 10pt, lang: data.lang, hyphenate: false)
#set par(leading: 0.55em, justify: false, spacing: 0.55em)
#set heading(numbering: none)

#show heading.where(level: 1): it => block(above: section-above, below: section-below, sticky: true)[
  #text(size: 11pt, weight: "bold")[#upper(it.body)]
  #v(-0.2em)
  #line(length: 100%, stroke: 0.4pt)
]

#let section(title) = heading(level: 1)[#title]

#let achievement(item) = block(width: 100%, breakable: false, below: block-gap)[
  #text(weight: "bold")[#item.title] \
  #text(style: "italic")[#item.meta] \
  #item.text
]

// --- page 1 : parcours figé -------------------------------------------------------------------

#let page1() = {
  text(size: 20pt, weight: "bold")[#data.identity.name]
  linebreak()
  text(size: 12pt)[#data.headline]
  if data.identity.contact.len() > 0 {
    linebreak()
    data.identity.contact.join("  ·  ")
  }
  if data.summary.len() > 0 {
    v(0.4em)
    data.summary.join(" ")
  }
  section(data.labels.career)
  for job in data.career {
    block(width: 100%, breakable: false, below: 0.6em)[
      #text(weight: "bold")[#job.title] — #job.employer#if job.location != none [, #job.location]
      #h(1fr) #job.period
      #if job.description != "" [ \ #job.description]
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
      #item.degree — #item.school, #item.year \
    ]
  }
  if data.certifications.len() > 0 {
    section(data.labels.certifications)
    for item in data.certifications [
      #item.name, #item.year \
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
}

// --- mesure ----------------------------------------------------------------------------------------

#let measure-all() = layout(size => context {
  // Hauteur d'une ligne de corps : écart entre un bloc de deux lignes et un bloc d'une ligne,
  // dans la largeur réelle de la page (interligne compris).
  let probe(body) = measure(block(width: size.width)[#body]).height
  let line = probe[A \ B] - probe[A]
  let lines(height) = calc.ceil((height / line) - 0.0001)
  for item in data.achievements {
    let height = measure(achievement(item), width: size.width).height + block-gap
    [#metadata((kind: "lines", id: item.id, lines: lines(height))) <m>]
  }
  let title-height = measure(section("X"), width: size.width).height + section-above + section-below
  let body-height = page.height - 2 * margin-y
  [#metadata((
    kind: "budget",
    lines: calc.floor(body-height / line + 0.0001),
    section-cost: lines(title-height),
    line-pt: line / 1pt,
  )) <m>]
})

#if data.mode == "measure" {
  measure-all()
} else {
  page1()
  context [#metadata((kind: "page1-end", page: here().page())) <m>]
  if data.mode == "full" {
    pagebreak()
    page2()
  }
}

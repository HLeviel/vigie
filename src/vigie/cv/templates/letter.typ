// Gabarit de la lettre de motivation (spec cv, section 8). Version = empreinte de ce fichier.
//
// Toutes les données arrivent en JSON par `sys.inputs.data` : jamais de texte concaténé dans le
// code Typst. Une colonne, texte sélectionnable, ni tableau ni image. Le nom, les coordonnées, la
// date, l'objet, la formule d'appel et de politesse sont posés par Vigie, jamais par le LLM ; les
// paragraphes sont ceux que le vérificateur a acceptés.
// Contrat de gabarit (docs/cv-template.md) : version déclarée, vérifiée avant toute compilation.
#let vigie-template-contract = "1"
#let data = json(bytes(sys.inputs.data))

#set page(paper: "a4", margin: (x: 22mm, y: 20mm))
#set text(font: data.font, size: 11pt, lang: data.lang, hyphenate: false)
#set par(leading: 0.6em, justify: false, spacing: 1em)

// Un élément des coordonnées ne se coupe jamais ; le retour à la ligne se fait entre deux éléments.
#let contact-line(items) = {
  for (index, item) in items.enumerate() {
    let shown = if item.url != none { link(item.url)[#item.text] } else { [#item.text] }
    box[#shown#if index < items.len() - 1 [~·]]
    if index < items.len() - 1 [ ]
  }
}

#text(size: 14pt, weight: "bold")[#data.name]
#if data.contact.len() > 0 {
  linebreak()
  contact-line(data.contact)
}

#v(1.2em)
#align(right)[#data.dateline]

#if data.company != none [
  #v(0.6em)
  #data.company
]

#v(1em)
#text(weight: "bold")[#data.subject]

#v(0.8em)
#data.salutation

#for paragraph in data.paragraphs [
  #paragraph

]

#data.closing

#v(0.8em)
#data.name

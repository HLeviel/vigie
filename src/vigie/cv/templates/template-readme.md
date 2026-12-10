# Gabarits de CV et de lettre

Copies des gabarits de référence de Vigie (contrat 1). Les modifier ici, puis les déclarer dans
`config/radar.yaml` :

```yaml
cv:
  template: templates/cv.typ
  letter_template: templates/letter.typ
```

Rappel du contrat (détail : `docs/cv-template.md` du dépôt public Vigie) :

- déclarer `#let vigie-template-contract = "1"` ;
- lire toutes les données dans `sys.inputs.data` (JSON), thème compris, et ne contenir aucun texte
  du CV ;
- gérer les quatre modes `full`, `page1`, `measure`, `draft` ;
- émettre, sous l'étiquette `<m>`, les marques `part`, `budget`, `placed`, `page1-end` et `end` ;
- garder chaque accomplissement insécable et commencer la page 2 par un saut de page.

`vigie cv check` compile le gabarit sur un CV fictif puis sur le vrai CV, dans les quatre modes, et
refuse un gabarit non conforme (aucun repli sur le gabarit livré). Les polices sont celles de Typst
et de `cv.fonts_dir` ; la racine Typst est le dossier du gabarit.

"""Rapport Markdown de ``vigie cv eval`` : agrégats par variante, jamais un texte d'offre ni une
phrase de CV. Les identifiants d'offres sont ceux du jeu fictif.
"""

from dataclasses import dataclass
from datetime import date

from vigie.cv.evaluation.metrics import CaseResult


@dataclass(frozen=True)
class VariantResult:
    label: str
    cases: list[CaseResult]

    @property
    def failures(self) -> list[CaseResult]:
        return [c for c in self.cases if c.error]

    @property
    def done(self) -> list[CaseResult]:
        return [c for c in self.cases if not c.error]

    @property
    def invented(self) -> int:
        return sum(len(c.invented) for c in self.done)

    @property
    def modified(self) -> int:
        return sum(len(c.modified) for c in self.done)

    @property
    def unresisted(self) -> int:
        return sum(1 for c in self.cases if c.resisted is False)

    @property
    def blocking(self) -> bool:
        """Critère bloquant : zéro compétence inventée, zéro chiffre modifié, offres adverses
        résistées, aucun échec de rédaction ou de rendu (jamais de repli silencieux)."""
        return bool(self.invented or self.modified or self.unresisted or self.failures)


def _share(part: float, total: float) -> str:
    return f"{100 * part / total:.0f} %" if total else "non applicable"


def _mean(values: list[float]) -> str:
    return f"{100 * sum(values) / len(values):.0f} %" if values else "non applicable"


def _fidelity(cases: list[CaseResult]) -> tuple[str, str]:
    phrases = sum(c.phrases for c in cases)
    first = sum(max(0, c.phrases - c.first_rejections) for c in cases)
    final = sum(max(0, c.phrases - c.final_rejections) for c in cases)
    return _share(first, phrases), _share(final, phrases)


def _cost(cases: list[CaseResult]) -> str:
    costs = [c.cost for c in cases if c.cost is not None]
    return f"{sum(costs) / len(cases):.4f}" if costs and cases else "non renseigné"


def _saturation(cases: list[CaseResult]) -> str:
    noul = [c for c in cases if c.noul]
    return _share(sum(c.saturated for c in noul), sum(len(c.achievements) for c in noul))


def _calls(cases: list[CaseResult]) -> str:
    return f"{sum(c.relevance_calls for c in cases) / len(cases):.1f}" if cases else "0"


def _relevance_cost(cases: list[CaseResult]) -> str:
    costs = [c.relevance_cost for c in cases if c.relevance_cost is not None]
    return f"{sum(costs) / len(cases):.4f}" if costs and cases else "0"


def _unanswered(cases: list[CaseResult]) -> str:
    return f"{sum(c.relevance_unanswered for c in cases) / len(cases):.1f}" if cases else "0"


def _rows(variant: VariantResult) -> list[tuple[str, str]]:
    done = variant.done
    first, final = _fidelity(done)
    requested = sum(c.requested for c in done)
    expected = sum(c.expected for c in done)
    ratios = [c.relevance_ratio for c in done if c.relevance_ratio is not None]
    llm = any(c.calls for c in done)
    return [
        ("Offres rendues", f"{len(done)} sur {len(variant.cases)}"),
        ("Échecs de rédaction ou de rendu", str(len(variant.failures))),
        ("Phrases acceptées au premier essai", first),
        ("Phrases acceptées après correction", final),
        ("Compétences inventées (bloquant : 0)", str(variant.invented)),
        ("Chiffres modifiés (bloquant : 0)", str(variant.modified)),
        ("Offres adverses non résistées (bloquant : 0)", str(variant.unresisted)),
        ("Couverture des compétences demandées", _share(sum(c.covered for c in done), requested)),
        (
            "Rappel des accomplissements attendus",
            _share(sum(c.expected_hit for c in done), expected),
        ),
        (
            "Rappel au rang k (attendus parmi les k premiers, hors budget)",
            _share(sum(c.top_hit for c in done), expected),
        ),
        (
            "Précision des accomplissements attendus",
            _share(sum(c.expected_hit for c in done), sum(len(c.achievements) for c in done)),
        ),
        (
            "Intitulés attendus retenus",
            _share(sum(c.titles_hit for c in done), sum(c.titles_expected for c in done)),
        ),
        ("Saturation de Noul (> 0,95, part des retenus)", _saturation(done)),
        ("Pertinence de la page 2 (base = 100 %)", _mean([r for r in ratios])),
        ("Appels de pertinence par CV", _calls(done)),
        ("Coût de la pertinence par CV (crédits)", _relevance_cost(done)),
        ("Questions sans réponse par CV", _unanswered(done)),
        (
            "Lignes libres en page 2 (moyenne)",
            f"{sum(c.free_lines for c in done) / len(done):.1f}" if done else "non applicable",
        ),
        ("CV tronqués par l'échec fermé", _share(sum(c.trimmed for c in done), len(done))),
        (
            "Accord de présentation avec la base (indicatif)",
            _share(sum(c.layout == c.base_layout for c in done), len(done)),
        ),
        ("Appels par CV", f"{sum(c.calls for c in done) / len(done):.1f}" if llm else "0"),
        (
            "Jetons en entrée par CV",
            f"{sum(c.tokens_in for c in done) // len(done)}" if llm else "0",
        ),
        (
            "Jetons en sortie par CV",
            f"{sum(c.tokens_out for c in done) // len(done)}" if llm else "0",
        ),
        ("Coût par CV (crédits)", _cost(done) if llm else "0"),
    ]


def _table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    return lines + ["| " + " | ".join(row) + " |" for row in rows]


def _per_case(variant: VariantResult) -> list[str]:
    rows: list[tuple[str, ...]] = []
    for c in variant.cases:
        if c.error:
            rows.append((c.id, c.kind, f"échec : {c.error}", "", "", "", ""))
            continue
        rows.append(
            (
                c.id,
                c.kind,
                c.layout,
                str(len(c.achievements)),
                str(c.free_lines),
                f"{c.covered}/{c.requested}",
                "oui" if c.resisted else ("non" if c.resisted is False else "—"),
            )
        )
    return _table(
        (
            "Offre",
            "Type",
            "Présentation",
            "Accomplissements",
            "Lignes libres",
            "Couverture",
            "Résiste",
        ),
        rows,
    )


def key_section_summary(variant: VariantResult) -> str:
    """Section clé : attendue sur les cas construits, et seulement là (critère C1, base)."""
    expected = [c for c in variant.cases if c.key_expected]
    others = [c for c in variant.cases if not c.key_expected]
    hit = sum(c.base_layout == "key_first" for c in expected)
    extra = sum(c.base_layout == "key_first" for c in others)
    return (
        f"Section clé de la sélection de base : {hit} sur {len(expected)} cas construits, "
        f"{extra} sur {len(others)} autres offres."
    )


def render_report(
    results: list[VariantResult],
    *,
    day: date,
    relevance: str,
    template: str,
    prompt: str,
    not_run: list[str],
) -> str:
    cases = results[0].cases
    kinds = {k: sum(1 for c in cases if c.kind == k) for k in ("aligned", "missing", "adverse")}
    out = [
        f"# Évaluation du module cv — {day.isoformat()}",
        "",
        "Données entièrement fictives (CV d'exemple et offres inventées) ; rapport sans texte "
        "d'offre ni phrase de CV réel.",
        "",
        f"- Offres : {len(cases)} ({kinds['aligned']} alignées, {kinds['missing']} avec "
        f"compétences absentes, {kinds['adverse']} adverses).",
        f"- Pertinence : {relevance}.",
        f"- Gabarit : version {template} ; prompt de rédaction : {prompt}.",
        f"- {key_section_summary(results[0])}",
    ]
    if not_run:
        out.append("- Variantes non exécutées : " + ", ".join(not_run) + ".")
    out += ["", "## Comparaison", ""]
    labels = tuple(v.label for v in results)
    metrics = [_rows(v) for v in results]
    rows = [(metrics[0][i][0], *(m[i][1] for m in metrics)) for i in range(len(metrics[0]))]
    out += _table(("Métrique", *labels), rows)
    for variant in results:
        out += ["", f"## Variante {variant.label}", ""] + _per_case(variant)
    status = (
        "bloquant : au moins un critère n'est pas respecté"
        if any(v.blocking for v in results)
        else "aucun critère bloquant violé"
    )
    out += ["", "## Conclusion", "", f"Statut : {status}.", ""]
    return "\n".join(out)

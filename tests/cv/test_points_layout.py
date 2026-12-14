"""Calcul de la place en points et marque `end` (spec cv 1.2, sections 3, 8 et 17)."""

import io

from pypdf import PdfReader

from tests.cv.verify_helpers import pick
from vigie.career.source import CvSource, load_cv_text
from vigie.cv.draft_render import check_layout, render_draft
from vigie.cv.measure import Measures, measure
from vigie.cv.render import Section, achievement_view, build_inputs, query_marks, reference_page1
from vigie.cv.schema import Draft

HEAD = (
    "identity: {name: A, headline: B}\ncareer: [{id: j, title: T, employer: E, start: 2020-01}]\n"
)


def cv_of(texts: list[str]) -> CvSource:
    rows = "".join(
        f"  - {{id: a{i}, job: j, start: 2020-02, title: 'Titre {i}', summary: '{t}'}}\n"
        for i, t in enumerate(texts)
    )
    return load_cv_text(HEAD + ("achievements:\n" + rows if rows else ""))


def words_for_lines() -> dict[int, str]:
    """Texte qui donne un bloc de `n` lignes (titre et dates compris) : n = 3, 4, 5, 6."""
    cv = cv_of(["mot " * words for words in range(1, 120)])
    measures = measure(cv, "fr")
    found: dict[int, str] = {}
    for item in cv.achievements:
        found.setdefault(measures.lines[item.id], item.summary)
    return found


TEXTS = words_for_lines()


def draft_of(cv: CvSource, **changes: object) -> Draft:
    data = {
        "offer_uid": "u",
        "cv_hash": cv.cv_hash,
        "language": "fr",
        "headline": "B",
        "summary": [],
        "experience": [],
        "education": [e.id for e in cv.education],
        "certifications": [c.id for c in cv.certifications],
        "highlights": {"jobs": [], "terms": []},
        "skills": [],
        "layout": "chronological",
        "key_achievements": [],
        "achievements": [pick(a.id) for a in cv.achievements],
        "letter": [],
        "gaps": [],
        "rationale": "",
    }
    return Draft.model_validate(data | changes)


def free_pt_of(cv: CvSource) -> tuple[int, float]:
    """Pages et place libre en points, lues dans la marque `end` du gabarit."""
    views = tuple(achievement_view(cv, item, "fr") for item in cv.achievements)
    inputs = build_inputs(
        cv, "fr", "draft", [], page1=reference_page1(cv), sections=[Section("R", views)]
    )
    end = next(m for m in query_marks(inputs) if m["kind"] == "end")
    return int(end["pages"]), float(end["free-pt"])


def old_rounded_lines_fit(measures: Measures, ids: list[str]) -> bool:
    """Ancienne méthode : lignes arrondies par bloc, espacement d'une ligne, titre en lignes."""
    total = sum(measures.lines[i] + 1 for i in ids)
    return total <= measures.budget.lines - measures.budget.section_cost


def just_fitting_cv() -> CvSource:
    for first in sorted(TEXTS, reverse=True):
        cv = cv_of([TEXTS[first], *[TEXTS[6]] * 9])
        measures = measure(cv, "fr")
        heights = [measures.heights[item.id] for item in cv.achievements]
        budget = measures.budget
        if budget.fits(heights, 1) and budget.body_pt - budget.occupied_pt(heights, 1) < 12:
            return cv
    raise AssertionError("aucune taille de premier bloc ne remplit la page à moins d'une ligne")


def test_ten_blocks_that_just_fit_in_points_are_not_lost_to_rounding() -> None:
    # Un bloc plus court et neuf de 6 lignes : la somme des hauteurs tient tout juste (moins d'une
    # ligne de marge) ; additionner des lignes arrondies, espacements compris, les aurait refusés.
    cv = just_fitting_cv()
    measures = measure(cv, "fr")
    ids = [item.id for item in cv.achievements]
    heights = [measures.heights[i] for i in ids]
    budget = measures.budget
    assert budget.fits(heights, 1)
    assert budget.body_pt - budget.occupied_pt(heights, 1) < budget.line_pt
    assert not old_rounded_lines_fit(measures, ids)
    # Une de plus ne tient plus.
    assert not budget.fits([*heights, heights[0]], 1)
    # Et c'est exact sur le PDF : deux pages, tout sur la page 2, rien de retiré.
    assert len(PdfReader(io.BytesIO(render_draft(draft_of(cv), cv, []).pdf)).pages) == 2
    result = render_draft(draft_of(cv), cv, [])
    assert [a["id"] for a in result.report["achievements"]] == ids
    assert result.rejections == ()
    assert check_layout(draft_of(cv), cv) == []


def test_points_keep_more_blocks_than_rounded_lines() -> None:
    cv = cv_of([TEXTS[3]] * 30)
    measures = measure(cv, "fr")
    ids = [item.id for item in cv.achievements]

    def largest(fits: object) -> int:
        count = 0
        while count < len(ids) and fits(ids[: count + 1]):  # type: ignore[operator]
            count += 1
        return count

    by_points = largest(
        lambda chosen: measures.budget.fits([measures.heights[i] for i in chosen], 1)
    )
    by_lines = largest(lambda chosen: old_rounded_lines_fit(measures, chosen))
    assert by_points > by_lines
    reduced = cv_of([TEXTS[3]] * by_points)
    assert free_pt_of(reduced)[0] == 2  # le calcul en points n'est pas optimiste


def test_overflow_is_removed_and_measured_in_points() -> None:
    cv = cv_of([TEXTS[3]] * 30)
    rejections = check_layout(draft_of(cv), cv)
    assert [(r.path, r.control) for r in rejections] == [("achievements", "Mise en page")]
    measures = measure(cv, "fr")
    expected = measures.budget.excess_lines([measures.heights[i.id] for i in cv.achievements], 1)
    assert rejections[0].element == f"{expected} ligne(s) en trop"
    rendered = render_draft(draft_of(cv), cv, [])
    height = measures.heights["a0"]
    physical = max(n for n in range(1, 31) if measures.budget.fits([height] * n, 1))
    # Le PDF fait foi : le modèle compte le titre de section (9 pt) que la mise en page
    # supprime en haut de page, il ne peut donc sous-estimer que d'un bloc.
    assert physical <= len(rendered.report["achievements"]) <= physical + 1
    assert len(PdfReader(io.BytesIO(rendered.pdf)).pages) == 2


# --- la marque `end` ne crée jamais de page ----------------------------------------------------


def nearly_full_cv() -> CvSource:
    """Blocs de 2 à 6 lignes dont la somme tient dans la page 2, au plus près du bas (< 1 ligne)."""
    sizes = sorted(TEXTS)
    sample = measure(cv_of([TEXTS[n] for n in sizes]), "fr")
    height = {n: sample.heights[f"a{i}"] for i, n in enumerate(sizes)}
    budget = sample.budget
    best: tuple[float, list[str]] | None = None
    for n2 in range(8):
        for n3 in range(25):
            for n4 in range(10):
                for n5 in range(8):
                    for n6 in range(8):
                        counts = {2: n2, 3: n3, 4: n4, 5: n5, 6: n6}
                        heights = [height[n] for n in sizes for _ in range(counts[n])]
                        free = budget.body_pt - budget.occupied_pt(heights, 1)
                        if heights and free >= 0 and (best is None or free < best[0]):
                            best = (free, [TEXTS[n] for n in sizes for _ in range(counts[n])])
    if best is not None:
        return cv_of(best[1])
    raise AssertionError("aucune combinaison ne remplit la page 2 à un point près")


def test_end_mark_never_adds_a_page_when_page_2_is_empty_full_or_almost_full() -> None:
    assert free_pt_of(cv_of([]))[0] == 2  # page 2 vide (titre seul)
    results = []
    for count in range(1, 24):
        for lines in (3, 4, 5):
            cv = cv_of([*[TEXTS[3]] * count, TEXTS[lines]])
            pages, free = free_pt_of(cv)
            if pages == 2:
                results.append(free)
                assert free >= 0
            else:
                assert pages == 3  # débordement franc, jamais « presque plein » qui s'ignore
    # une page 2 pleine à un point près : pas de page fantôme (cas construit dans les points)
    results.append(free_pt_of(nearly_full_cv())[1])
    assert min(results) < 12.1 and max(results) > 100  # et des pages bien moins remplies


def test_free_lines_and_points_are_reported() -> None:
    cv = cv_of([TEXTS[3]] * 10)
    report = render_draft(draft_of(cv), cv, []).report["page2"]
    assert report["free_pt"] > 0 and report["free_lines"] == int(report["free_pt"] // 12.08)
    assert report["occupied_pt"] > 0 and report["budget_lines"] == 63

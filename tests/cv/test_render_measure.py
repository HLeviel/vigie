import io
import json
from pathlib import Path

import pytest
from pypdf import PdfReader

from vigie.career.source import Achievement, CvSource, load_cv_file, load_cv_text
from vigie.cv import measure as measure_module
from vigie.cv.measure import LinesCache, measure, measure_views
from vigie.cv.render import (
    RenderError,
    achievement_view,
    all_views,
    build_inputs,
    compile_pdf,
    full_cv_pdf,
    month_label,
    page1_fits,
    period,
    query_marks,
    template_version,
)

EXAMPLE_CV = Path(__file__).parents[2] / "config" / "cv.example.yaml"
CV = load_cv_file(EXAMPLE_CV)


def pdf_pages(pdf: bytes) -> list[list[str]]:
    reader = PdfReader(io.BytesIO(pdf))
    return [(page.extract_text() or "").splitlines() for page in reader.pages]


def lines_in_pdf(cv: CvSource, language: str = "fr") -> dict[str, int]:
    """Lignes de texte de chaque accomplissement : de son titre au titre suivant."""
    pages = pdf_pages(full_cv_pdf(cv, language))  # type: ignore[arg-type]
    flat = [line.strip() for page in pages[1:] for line in page if line.strip()]
    flat = flat[1:]  # titre de section « Réalisations »
    if cv.activities:  # section « Activités » : dernière section du CV, hors des accomplissements
        flat = flat[: flat.index("ACTIVITÉS" if language == "fr" else "INTERESTS")]
    titles = [item.title for item in cv.achievements]
    starts = [next(i for i, line in enumerate(flat) if line.startswith(title)) for title in titles]
    ends = [*starts[1:], len(flat)]
    return {
        item.id: end - start for item, start, end in zip(cv.achievements, starts, ends, strict=True)
    }


# --- mesure ------------------------------------------------------------------------------------


def test_measured_lines_match_the_lines_in_the_pdf() -> None:
    measures = measure(CV, "fr")
    in_pdf = lines_in_pdf(CV)
    # spec 1.2 : lignes = hauteur du bloc seule, sans espacement : exactement les lignes du PDF
    assert measures.lines == in_pdf
    assert min(in_pdf.values()) >= 3 and max(in_pdf.values()) >= 5  # de 3 à plusieurs lignes


def test_measure_follows_the_width_of_the_page() -> None:
    long = "mot " * 400
    text = (
        "identity: {name: A, headline: B}\n"
        "career: [{id: j, title: T, employer: E, start: 2020-01}]\n"
        f"achievements: [{{id: a, job: j, start: 2020-02, title: Titre, summary: '{long}'}}]\n"
    )
    cv = load_cv_text(text)
    lines = measure(cv, "fr").lines["a"]
    assert lines == lines_in_pdf(cv)["a"] and lines > 12


def test_budget_is_exposed_in_points_and_lines() -> None:
    result = measure(CV, "fr")
    budget = result.budget
    assert 700 < budget.body_pt < 800 and budget.gap_pt == 8.0 and 11 < budget.line_pt < 14
    assert 50 < budget.lines < 80 and 1 <= budget.section_cost <= 4
    # la place des activités est déduite du budget avant toute sélection (section 3)
    assert budget.reserved_pt > budget.line_pt and budget.available_pt == (
        budget.body_pt - budget.reserved_pt
    )
    assert budget.lines == int(budget.available_pt // budget.line_pt)
    assert all(h > 0 for h in result.heights.values())
    assert result.lines == {i: budget.lines_for(h) for i, h in result.heights.items()}
    heights = [30.0, 40.0]
    assert budget.occupied_pt(heights, 2) == 70.0 + budget.gap_pt + 2 * budget.title_pt
    assert budget.occupied_pt([], 1) == budget.title_pt
    assert budget.fits(heights, 1) and not budget.fits([budget.available_pt], 1)
    assert budget.excess_lines(heights, 1) == 0
    assert budget.excess_lines([budget.available_pt], 1) == budget.lines_for(budget.title_pt)
    assert budget.fits([budget.available_pt - budget.title_pt], 1)


def test_selection_within_the_budget_fits_on_one_page() -> None:
    result = measure(CV, "fr")
    chosen: list[Achievement] = []
    heights: list[float] = []
    for item in CV.achievements:  # remplissage glouton dans l'ordre du fichier, en points
        if result.budget.fits([*heights, result.heights[item.id]], 1):
            chosen.append(item)
            heights.append(result.heights[item.id])
    assert 10 < len(chosen) < len(CV.achievements)  # le budget oblige à choisir
    reduced = CV.model_copy(update={"achievements": chosen})
    pages = pdf_pages(full_cv_pdf(reduced, "fr"))
    assert len(pages) == 2  # page 1 + une page d'accomplissements : jamais de page 3
    assert len(full_pages(CV)) == 3  # le CV complet, lui, en prend davantage


def full_pages(cv: CvSource) -> list[list[str]]:
    return pdf_pages(full_cv_pdf(cv, "fr"))


def test_english_uses_text_en_when_it_exists() -> None:
    fr, en = measure(CV, "fr"), measure(CV, "en")
    views = {v.id: v for v in all_views(CV, "en")}
    assert views["ach.alpha-rag"].summary.startswith("Built a RAG engine")
    assert views["ach.alpha-rag"].bullets[0].text.startswith("Response time cut by 3x")
    assert views["ach.alpha-agent"].summary == next(
        a.summary for a in CV.achievements if a.id == "ach.alpha-agent"
    )  # pas de summary_en : texte source
    assert fr.lines.keys() == en.lines.keys()


# --- cache -------------------------------------------------------------------------------------


def test_cache_is_used_then_invalidated_by_text_language_and_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cache" / "lines.json"
    first = measure(CV, "fr", LinesCache(path))
    assert (first.measured, first.cached) == (17, 0)
    calls: list[int] = []
    original = measure_module.query_marks
    monkeypatch.setattr(
        measure_module, "query_marks", lambda inputs: calls.append(1) or original(inputs)
    )
    second = measure(CV, "fr", LinesCache(path))
    assert (second.measured, second.cached) == (0, 17) and calls == []
    assert second.lines == first.lines and second.budget == first.budget
    # texte modifié : seule l'entrée concernée est refaite
    changed = [a.model_copy(update={"summary": a.summary + " Suite."}) for a in CV.achievements[:1]]
    edited = CV.model_copy(update={"achievements": [*changed, *CV.achievements[1:]]})
    third = measure(edited, "fr", LinesCache(path))
    assert (third.measured, third.cached) == (1, 16) and len(calls) == 1
    # autre langue : mesure refaite pour les textes qui changent, entrées nouvelles pour la langue
    fourth = measure(CV, "en", LinesCache(path))
    assert fourth.measured == 17
    # nouvelle version du gabarit : tout est refait
    monkeypatch.setattr(measure_module, "template_version", lambda: "autre-version")
    fifth = measure(CV, "fr", LinesCache(path))
    assert fifth.measured == 17


def test_unreadable_or_foreign_cache_is_ignored(tmp_path: Path) -> None:
    for content in ("pas du json", '{"format": 99, "entries": {}}', "[1]", '{"format": 1}'):
        path = tmp_path / "c.json"
        path.write_text(content, encoding="utf-8")
        assert measure(CV, "fr", LinesCache(path)).measured == 17
    bad = tmp_path / "bad.json"
    version = template_version()
    entries = {f"budget|fr|{version}": {"lines": "x"}, "lines|ach.alpha-rag": -3}
    bad.write_text(json.dumps({"format": 1, "entries": entries}), encoding="utf-8")
    assert measure(CV, "fr", LinesCache(bad)).measured == 17


def test_cache_that_cannot_be_written_is_not_an_error(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    assert measure(CV, "fr", LinesCache(blocker / "sub" / "c.json")).measured == 17


def test_incomplete_measure_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measure_module, "query_marks", lambda inputs: [])
    with pytest.raises(RenderError, match="incomplète"):
        measure(CV, "fr")


# --- page 1 et rendu ----------------------------------------------------------------------------


def test_page_1_fits_for_the_example_and_overflows_when_too_long() -> None:
    assert page1_fits(CV, "fr") and page1_fits(CV, "en")
    longer = CV.model_copy(
        update={"summary": [CV.summary[0].model_copy(update={"text": "Très long. " * 800})]}
    )
    assert not page1_fits(longer, "fr")


def test_full_cv_has_page_1_then_all_achievements() -> None:
    pages = full_pages(CV)
    assert pages[0][0] == "Camille Exemple"
    page1 = "\n".join(pages[0])
    for expected in (
        "EXPÉRIENCE",
        "PARCOURS",
        "COMPÉTENCES",
        "FORMATION",
        "LANGUES",
        "Anglais (C1)",
    ):
        assert expected in page1
    assert "Alpha Industrie" in page1 and "Moteur de recherche documentaire RAG" not in page1
    assert pages[1][0] == "RÉALISATIONS"
    rest = "\n".join(line for page in pages[1:] for line in page)
    assert all(item.title in rest for item in CV.achievements)


def test_english_labels_and_months() -> None:
    page1 = "\n".join(pdf_pages(full_cv_pdf(CV, "en"))[0])
    assert "EXPERIENCE" in page1 and "present" in page1 and "Jan 2019" in page1
    assert month_label("2024-02", "fr") == "févr. 2024" and month_label(None, "fr") == "aujourd'hui"
    assert period("2015-03", "2018-12", "fr") == "mars 2015 à déc. 2018"


def test_special_characters_are_rendered_as_is_and_cannot_alter_the_template() -> None:
    nasty = "#set page(width: 1pt) *gras* $x$ _it_ @ref \\ <lab> `raw` //"
    text = (
        f"identity: {{name: 'Nom {nasty}', headline: 'Titre {nasty}'}}\n"
        f"career: [{{id: j, title: 'T {nasty}', employer: 'E {nasty}', start: 2020-01}}]\n"
        "achievements:\n"
        f"  - {{id: a, job: j, start: 2020-02, title: 'Titre {nasty}', summary: 'Texte {nasty}',\n"
        f"     bullets: [{{id: a.1, text: 'Puce {nasty}'}}]}}\n"
    )
    cv = load_cv_text(text)
    pages = pdf_pages(full_cv_pdf(cv, "fr"))
    assert len(pages) == 2  # la consigne Typst du texte n'a pas modifié la page
    flat = [" ".join(" ".join(page).split()) for page in pages]  # les longues lignes se replient
    assert f"Nom {nasty}" in flat[0]
    assert f"Texte {nasty}" in flat[1] and f"• Puce {nasty}" in flat[1]
    assert measure(cv, "fr").lines["a"] >= 3


def test_pdf_text_is_selectable_in_reading_order() -> None:
    page = pdf_pages(full_cv_pdf(CV, "fr"))[0]
    order = [
        next(i for i, line in enumerate(page) if key in line)
        for key in (
            "Camille Exemple",
            "Ingénieur data",
            "EXPÉRIENCE",
            "PARCOURS",
            "COMPÉTENCES",
            "FORMATION",
            "LANGUES",
        )
    ]
    assert order == sorted(order)


def test_compile_errors_do_not_leak_data(monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = build_inputs(CV, "fr", "full", [])
    inputs["data"] = '{"secret": "Camille"}'
    for call in (compile_pdf, query_marks):
        with pytest.raises(RenderError) as err:
            call(inputs)
        assert "Camille" not in str(err.value)


def test_template_version_is_a_stable_fingerprint() -> None:
    assert template_version() == template_version() and len(template_version()) == 12


def test_unreadable_budget_or_height_entries_are_measured_again(tmp_path: Path) -> None:
    path = tmp_path / "lines.json"
    first = measure(CV, "fr", LinesCache(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    for key in data["entries"]:
        if key.startswith("budget|"):
            data["entries"][key] = {"body_pt": "x"}  # format de budget illisible
        else:
            data["entries"][key] = -1  # hauteur invalide
    path.write_text(json.dumps(data), encoding="utf-8")
    again = measure(CV, "fr", LinesCache(path))
    assert again.measured == 17 and again.heights == first.heights
    assert again.budget == first.budget


# --- intitulés multiples (spec 1.10) --------------------------------------------------------------

LONG_ALT = " ".join(["intitulé"] * 40)
TITLES_CV = load_cv_text(
    "identity: {name: A, headline: B}\n"
    "career: [{id: j, title: T, employer: E, start: 2020-01}]\n"
    "achievements:\n"
    "  - id: a\n    job: j\n    start: 2020-02\n    title: Court\n    title_en: Short\n"
    "    summary: Résumé\n"
    "    alt_titles:\n"
    f"      - {{id: a.long, text: '{LONG_ALT}'}}\n"
    "      - {id: a.court, text: Autre, text_en: Other}\n"
)


def test_title_line_is_measured_for_every_title() -> None:
    result = measure(TITLES_CV, "fr")
    assert set(result.title_lines) == {"a", "a.long", "a.court"}
    assert result.title_lines["a"] == result.title_lines["a.court"] == 1
    assert result.title_lines["a.long"] > 1
    # le CV complet, `lines` et la sélection de base utilisent l'intitulé par défaut
    assert result.parts["a"].title == result.title_lines["a"]
    assert [v.title for v in all_views(TITLES_CV, "fr")] == ["Court"]
    assert [v.title for v in all_views(TITLES_CV, "en")] == ["Short"]


def test_a_draft_title_is_measured_in_the_achievement_height() -> None:
    item = TITLES_CV.achievements[0]
    default = achievement_view(TITLES_CV, item, "fr")
    long = achievement_view(TITLES_CV, item, "fr", "a.long")
    assert long.title == LONG_ALT and long.id == "a" and long.title_id == "a.long"
    assert achievement_view(TITLES_CV, item, "fr", "a").title_id is None
    short = measure_views(TITLES_CV, "fr", [default]).heights["a"]
    assert measure_views(TITLES_CV, "fr", [long]).heights["a"] > short


def test_title_cache_key_depends_on_title_id_text_and_language() -> None:
    item = TITLES_CV.achievements[0]
    keys = {
        achievement_view(TITLES_CV, item, "fr").title_part().key,
        achievement_view(TITLES_CV, item, "en").title_part().key,
        achievement_view(TITLES_CV, item, "fr", "a.court").title_part().key,
        achievement_view(TITLES_CV, item, "en", "a.court").title_part().key,
        achievement_view(TITLES_CV, item, "fr", "a.long").title_part().key,
    }
    assert len(keys) == 5


def test_alternative_titles_are_cached(tmp_path: Path) -> None:
    cache = LinesCache(tmp_path / "c.json")
    first = measure(TITLES_CV, "fr", cache)
    again = measure(TITLES_CV, "fr", LinesCache(tmp_path / "c.json"))
    assert first.measured == 1 and again.measured == 0 and again.title_lines == first.title_lines

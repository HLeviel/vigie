import io
from datetime import date
from typing import Any

import pytest
from pypdf import PdfReader

from tests.cv.verify_helpers import CV, check, draft, with_text
from vigie.cv.draft_render import (
    LAYOUT_CONTROL,
    output_stem,
    plan_draft,
    render_draft,
    slug,
    to_markdown,
)
from vigie.cv.measure import LinesCache
from vigie.cv.render import (
    Page1,
    RenderError,
    Section,
    bold_segments,
    build_inputs,
    full_cv_pdf,
    reference_page1,
)
from vigie.cv.schema import Draft
from vigie.cv.verify import Rejection

ALL_IDS = [item.id for item in CV.achievements]


def pages(pdf: bytes) -> list[str]:
    reader = PdfReader(io.BytesIO(pdf))
    return [page.extract_text() or "" for page in reader.pages]


def flat(text: str) -> str:
    return " ".join(text.split())


def render(d: Draft, rejections: list[Rejection] | None = None, **options: Any) -> Any:
    found = check(d) if rejections is None else rejections
    return render_draft(d, CV, found, cache=LinesCache(None), **options)


def full_draft(**changes: Any) -> Draft:
    return draft(achievements=[{"source": i, "text": None} for i in ALL_IDS], **changes)


def titles_in_order(text: str, ids: list[str]) -> list[str]:
    by_id = {item.id: item.title for item in CV.achievements}
    found = sorted((flat(text).index(by_id[i]), i) for i in ids if by_id[i] in flat(text))
    return [i for _, i in found]


# --- deux pages, sections, ordre -------------------------------------------------------------


def test_clean_draft_renders_two_pages_with_chronological_section() -> None:
    result = render(draft())
    first, second = pages(result.pdf)
    assert PdfReader(io.BytesIO(result.pdf)).pages.__len__() == 2
    assert "Camille Exemple" in first and "Ingénieur IA" in first
    assert "RÉALISATIONS" in second and "Moteur de recherche documentaire RAG" in second
    assert "EXPÉRIENCES CLÉS" not in second
    assert result.report["layout"] == "chronological"
    assert result.rejections == ()


def test_key_section_titles_and_split_in_french_and_english() -> None:
    d = draft(
        layout="key_first",
        key_achievements=[{"source": "ach.alpha-rag", "text": None}],
        achievements=[{"source": "ach.exemple-team", "text": None}],
    )
    second = flat(pages(render(d).pdf)[1])
    assert second.index("EXPÉRIENCES CLÉS POUR CE POSTE") < second.index("AUTRES RÉALISATIONS")
    english = draft(
        language="en",
        layout="key_first",
        key_achievements=[{"source": "ach.alpha-rag", "text": None}],
        achievements=[{"source": "ach.exemple-team", "text": None}],
    )
    text = flat(pages(render(english).pdf)[1])
    assert "KEY EXPERIENCE FOR THIS ROLE" in text and "OTHER ACHIEVEMENTS" in text
    assert "Feb 2024" in text  # dates dans la langue du brouillon


def test_key_first_without_other_achievements_has_a_single_section() -> None:
    d = draft(
        layout="key_first",
        key_achievements=[{"source": "ach.alpha-rag", "text": None}],
        achievements=[],
    )
    second = flat(pages(render(d).pdf)[1])
    assert "EXPÉRIENCES CLÉS" in second and "AUTRES RÉALISATIONS" not in second


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        ("recent_first", ["ach.alpha-rag", "ach.exemple-team", "ach.modele-nn"]),
        ("oldest_first", ["ach.modele-nn", "ach.exemple-team", "ach.alpha-rag"]),
    ],
)
def test_chronological_order_is_imposed_even_if_the_draft_is_disordered(
    order: str, expected: list[str]
) -> None:
    disordered = ["ach.exemple-team", "ach.modele-nn", "ach.alpha-rag"]
    d = draft(achievements=[{"source": i, "text": None} for i in disordered])
    result = render(d, order=order)
    assert titles_in_order(pages(result.pdf)[1], expected) == expected
    assert [a["id"] for a in result.report["achievements"]] == expected
    headings = [line[4:] for line in result.markdown.splitlines() if line.startswith("### ")]
    by_id = {item.id: item.title for item in CV.achievements}
    assert headings == [by_id[i] for i in expected]


def test_key_section_keeps_the_draft_order() -> None:
    d = draft(
        layout="key_first",
        key_achievements=[
            {"source": "ach.exemple-team", "text": None},
            {"source": "ach.alpha-rag", "text": None},
        ],
        achievements=[],
    )
    result = render(d)
    assert [a["id"] for a in result.report["achievements"]] == ["ach.exemple-team", "ach.alpha-rag"]


def test_layout_rules_are_imposed_at_render() -> None:
    many = [{"source": i, "text": None} for i in ALL_IDS[:5]]
    d = draft(layout="key_first", key_achievements=many, achievements=[])
    plan = plan_draft(d, CV, check(d), key_max=3, letter_max_words=250)
    assert len(plan.key) == 3 and len(plan.others) == 2  # le reste passe dans la suite
    chrono = draft(layout="chronological", key_achievements=many[:2], achievements=[])
    plan = plan_draft(chrono, CV, check(chrono), key_max=3, letter_max_words=250)
    assert plan.key == () and len(plan.others) == 2
    empty = draft(layout="key_first", key_achievements=[], achievements=many[:2])
    plan = plan_draft(empty, CV, check(empty), key_max=3, letter_max_words=250)
    assert plan.key == ()


def test_duplicate_achievement_is_rejected_and_rendered_once() -> None:
    d = draft(
        achievements=[{"source": "ach.alpha-rag", "text": None}] * 2,
    )
    rejections = check(d)
    assert [(r.control, r.element) for r in rejections] == [("Sources", "ach.alpha-rag")]
    result = render(d, rejections)
    assert flat(pages(result.pdf)[1]).count("Moteur de recherche documentaire RAG") == 1
    assert len(result.report["achievements"]) == 1


# --- échec fermé -------------------------------------------------------------------------------


def test_rejected_reformulation_is_replaced_by_the_source_text() -> None:
    d = with_text("ach.alpha-rag", "Moteur RAG sur 99 000 documents, réponse en 3 secondes.")
    rejections = check(d)
    assert rejections
    result = render(d, rejections)
    second = flat(pages(result.pdf)[1])
    assert "99 000" not in second and CV.achievements[0].text.split(",")[0] in second
    assert "99 000" not in result.markdown
    assert result.report["reformulations"] == {"kept": 0, "replaced_by_source": 1}


def test_accepted_reformulation_is_kept() -> None:
    d = with_text("ach.alpha-rag", "Moteur de recherche RAG sur 40 000 documents.")
    assert check(d) == []
    result = render(d)
    assert "recherche RAG sur 40 000 documents" in flat(pages(result.pdf)[1])
    assert result.report["reformulations"]["kept"] == 1


def test_fully_rejected_draft_renders_only_source_texts() -> None:
    d = draft(
        headline="Architecte Kubernetes senior",
        summary=[{"text": "Dix ans de Kubernetes chez Google.", "sources": ["sum.1"]}],
        skills=[{"group": "IA", "items": ["kubernetes", "rag"]}, {"group": "Inconnu", "items": []}],
        highlights={"jobs": ["job.inconnu"], "terms": ["Google"]},
        achievements=[
            {"source": "ach.alpha-rag", "text": "Gestion de 99 clusters Kubernetes."},
            {"source": "ach.inconnu", "text": None},
        ],
        letter=[{"text": "Je connais Kubernetes.", "sources": ["sum.1"]}],
        gaps=["kubernetes"],
    )
    rejections = check(d)
    result = render(d, rejections)
    first, second = (flat(t) for t in pages(result.pdf))
    reference = reference_page1(CV)
    assert reference.headline in first and "Kubernetes" not in first + second
    assert CV.summary[0].text in first and "Google" not in first
    assert "rag" in first and "Inconnu" not in first
    assert "Moteur de recherche documentaire RAG" in second and "99" not in second
    assert result.letter == () and result.report["letter"] == {"kept": 0, "dropped": 1}
    assert result.report["gaps"] == []  # une lacune qui apparaît dans le CV est retirée
    assert result.report["fallbacks"]["headline"] and result.report["fallbacks"]["summary"]
    assert "Kubernetes" not in result.markdown


def test_rejected_highlights_are_dropped() -> None:
    d = draft(highlights={"jobs": ["job.inconnu", "job.exemple"], "terms": ["Google", "santé"]})
    plan = plan_draft(d, CV, check(d), key_max=3, letter_max_words=250)
    assert plan.page1.bold_jobs == {"job.exemple"} and plan.page1.bold_terms == ("santé",)


def test_letter_sentences_rejected_are_removed_and_the_rest_kept() -> None:
    d = draft(
        letter=[
            {
                "text": "Mon travail sur le moteur RAG a porté sur 40 000 documents.",
                "sources": ["ach.alpha-rag"],
            },
            {"text": "Je gérais 12 000 utilisateurs.", "sources": ["ach.alpha-rag"]},
        ]
    )
    plan = plan_draft(d, CV, check(d), key_max=3, letter_max_words=250)
    assert [p.sources for p in plan.letter] == [["ach.alpha-rag"]]
    assert len(plan.letter) == 1 and "40 000" in plan.letter[0].text


def test_letter_too_long_loses_its_last_paragraphs() -> None:
    long = " ".join(["mot"] * 30)
    d = draft(letter=[{"text": long, "sources": ["sum.1"]}] * 3)
    rejections = check(d, letter_max_words=70)
    assert any(r.path == "letter" for r in rejections)
    plan = plan_draft(d, CV, rejections, key_max=3, letter_max_words=70)
    assert len(plan.letter) == 2


# --- débordement --------------------------------------------------------------------------------


def test_overflowing_draft_never_exceeds_two_pages_and_drops_the_last_cited() -> None:
    d = full_draft()
    result = render(d)
    assert len(PdfReader(io.BytesIO(result.pdf)).pages) == 2
    kept = [a["id"] for a in result.report["achievements"]]
    assert 0 < len(kept) < len(ALL_IDS)
    removed = [i for i in ALL_IDS if i not in kept]
    assert removed == ALL_IDS[len(kept) :]  # sans pertinence : le dernier cité part en premier
    layout = [r for r in result.rejections if r.control == LAYOUT_CONTROL]
    assert len(layout) == len(removed)
    assert all(r.element.endswith("ligne(s) en trop") for r in layout)
    assert result.report["page2"]["free_lines"] >= 0


def test_overflow_removes_by_increasing_relevance() -> None:
    relevance = {i: float(n) for n, i in enumerate(reversed(ALL_IDS))}  # le premier est le meilleur
    relevance["ach.modele-nlp"] = 100.0  # le dernier cité, mais le plus pertinent
    result = render(full_draft(), relevance=relevance)
    kept = {a["id"] for a in result.report["achievements"]}
    assert "ach.modele-nlp" in kept and "ach.alpha-rag" in kept
    assert "ach.modele-forecast" not in kept


def test_overflow_removes_the_other_achievements_before_the_key_section() -> None:
    key = [{"source": i, "text": None} for i in ("ach.exemple-video", "ach.modele-forecast")]
    others = [
        {"source": i, "text": None}
        for i in ALL_IDS
        if i not in ("ach.exemple-video", "ach.modele-forecast")
    ]
    d = draft(layout="key_first", key_achievements=key, achievements=others)
    result = render(d)
    sections = {a["id"]: a["section"] for a in result.report["achievements"]}
    assert sections["ach.exemple-video"] == "key" and sections["ach.modele-forecast"] == "key"
    assert any(v == "others" for v in sections.values())


def test_the_key_section_itself_is_trimmed_when_it_alone_overflows() -> None:
    long = CV.achievements
    d = draft(
        layout="key_first",
        key_achievements=[{"source": i.id, "text": None} for i in long[:3]],
        achievements=[],
    )
    result = render(d, key_max=3)
    assert len(PdfReader(io.BytesIO(result.pdf)).pages) == 2 and result.report["achievements"]


def test_empty_selection_still_renders_two_pages() -> None:
    result = render(draft(achievements=[]))
    assert len(PdfReader(io.BytesIO(result.pdf)).pages) == 2
    assert "RÉALISATIONS" in pages(result.pdf)[1]
    assert result.report["achievements"] == []


def test_page1_overflow_falls_back_to_plain_then_to_the_reference() -> None:
    huge = " ".join(["Ingénieur data et IA."] * 500)
    d = draft(summary=[{"text": huge, "sources": ["sum.1"]}])
    result = render(d, [])  # on force : le vérificateur n'aurait pas accepté cette accroche
    assert result.report["page1"] == "référence"
    assert huge not in flat(pages(result.pdf)[0])
    assert ("page1", LAYOUT_CONTROL, "déborde") in {
        (r.path, r.control, r.element) for r in result.rejections
    }
    assert len(PdfReader(io.BytesIO(result.pdf)).pages) == 2


def test_page1_that_cannot_fit_even_as_reference_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import vigie.cv.draft_render as module

    monkeypatch.setattr(module, "query_marks", lambda inputs: [{"kind": "page1-end", "page": 2}])
    with pytest.raises(RenderError, match="page 1"):
        render(draft())


def test_two_pages_cannot_be_reached_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import vigie.cv.draft_render as module

    def marks(inputs: dict[str, str]) -> list[dict[str, Any]]:
        return [{"kind": "page1-end", "page": 1}, {"kind": "end", "pages": 3, "free-pt": 0}]

    monkeypatch.setattr(module, "query_marks", marks)
    with pytest.raises(RenderError, match="deux pages"):
        render(draft())


# --- parcours, gras, caractères spéciaux ---------------------------------------------------------


def career_text(page: str, start: str = "PARCOURS", end: str = "COMPÉTENCES") -> str:
    text = flat(page)
    return text[text.index(start) : text.index(end)]


def test_career_text_is_identical_to_the_full_cv_whatever_the_draft() -> None:
    reference = career_text(pages(full_cv_pdf(CV, "fr"))[0])
    plain = render(draft(highlights={"jobs": [], "terms": []}))
    bold = render(
        draft(highlights={"jobs": ["job.exemple"], "terms": ["santé", "Alpha Industrie"]})
    )
    rewritten = render(draft(headline="Ingénieur", summary=[], skills=[]))
    for result in (plain, bold, rewritten):
        assert career_text(pages(result.pdf)[0]) == reference
    english = pages(render(draft(language="en")).pdf)[0]
    reference_en = pages(full_cv_pdf(CV, "en"))[0]
    assert career_text(english, "CAREER", "SKILLS") == career_text(reference_en, "CAREER", "SKILLS")


def test_bold_segments_cover_each_term_case_sensitively_without_overlap() -> None:
    text = "santé et Santé, santé publique"
    assert bold_segments(text, ("santé",)) == [
        {"text": "santé", "bold": True},
        {"text": " et Santé, ", "bold": False},
        {"text": "santé", "bold": True},
        {"text": " publique", "bold": False},
    ]
    merged = bold_segments("Alpha Industrie", ("Alpha", "Alpha Industrie", "Industrie"))
    assert merged == [{"text": "Alpha Industrie", "bold": True}]
    assert bold_segments("texte", ("absent", "")) == [{"text": "texte", "bold": False}]
    assert bold_segments("", ("x",)) == []


def test_bold_is_data_never_markup() -> None:
    page1 = Page1("T", (), (), bold_jobs=frozenset({"job.freelance"}), bold_terms=("santé",))
    inputs = build_inputs(CV, "fr", "draft", [], page1=page1, sections=[Section("S", ())])
    import json

    data = json.loads(inputs["data"])
    freelance = data["career"][0]
    assert freelance["bold"] is True and {"text": "santé", "bold": True} in freelance["segments"]
    assert "*" not in freelance["description"] and data["career"][1]["bold"] is False


def test_special_characters_in_texts_appear_as_is() -> None:
    nasty = "#set page(width: 1pt) *gras* $x$ _y_ @ref <lab> \\"
    d = with_text("ach.alpha-rag", nasty)
    result = render(d, [])  # texte hors vérificateur : le rendu doit le recopier tel quel
    assert flat(nasty) in flat(pages(result.pdf)[1])
    assert len(PdfReader(io.BytesIO(result.pdf)).pages) == 2
    assert "\\#set page" in result.markdown and "\\*gras\\*" in result.markdown


# --- Markdown, fichiers -------------------------------------------------------------------------


def test_markdown_has_the_same_content_as_the_pdf() -> None:
    d = draft(
        layout="key_first",
        key_achievements=[{"source": "ach.alpha-rag", "text": None}],
        achievements=[{"source": "ach.exemple-team", "text": None}],
        highlights={"jobs": ["job.freelance"], "terms": ["santé"]},
    )
    markdown = render(d).markdown
    assert markdown.startswith("# Camille Exemple\n")
    for expected in (
        "## Expérience",
        "- 12 ans en développement d'applications de données",
        "## Parcours",
        "**Consultant data et IA indépendant** — **Indépendant**, Lyon (janv. 2019 – présent)",
        "de la **santé**",
        "## Compétences",
        "- **IA** : rag, embeddings",
        "## Expériences clés pour ce poste",
        "## Autres réalisations",
        "### Moteur de recherche documentaire RAG",
        "## Langues",
    ):
        assert expected in markdown
    assert markdown.endswith("\n") and not markdown.endswith("\n\n")


def test_markdown_without_optional_sections() -> None:
    bare = CV.model_copy(
        update={"education": [], "certifications": [], "languages": [], "summary": []}
    )
    out = to_markdown(bare, "fr", reference_page1(bare), [Section("Réalisations", ())])
    assert "## Formation" not in out and "## Langues" not in out and "## Certifications" not in out


def test_file_names_are_reduced_to_ascii_slugs() -> None:
    assert slug("Acme Robotics & Co.") == "acme-robotics-co"
    assert slug("Société Générale") == "societe-generale"
    assert slug("###") == "offre"
    assert output_stem("Écoles d'Été", date(2026, 12, 7)) == "cv-ecoles-d-ete-2026-12-07"


def test_report_has_no_sentence_and_lists_the_selection() -> None:
    result = render(draft(rationale="Mise en avant du RAG."))
    report = result.report
    assert report["rationale"] == "Mise en avant du RAG." and report["tokens"] is None
    assert report["achievements"][0] == {
        "id": "ach.alpha-rag",
        "section": "others",
        "lines": 3,
        "reformulated": False,
    }
    assert set(report["page2"]) == {
        "budget_lines",
        "used_lines",
        "free_lines",
        "free_pt",
        "occupied_pt",
    }
    assert report["page1"] == "brouillon" and report["layout_rejections"] == 0

"""Lignes d'expérience (spec cv, sections 3, 4 et 8) : section facultative de la page 1."""

import io
import json
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader
from typer.testing import CliRunner

from tests.cv.make_helpers import invoke, prepare_environment
from tests.cv.test_config_and_cli import write_config
from tests.cv.test_source import MINIMAL
from tests.cv.verify_helpers import CV, EXAMPLE_CV, check, draft, found, letter
from vigie.career.source import CvSource, CvSourceError, load_cv_text
from vigie.cv.draft_render import render_draft, to_markdown
from vigie.cv.measure import LinesCache, measure
from vigie.cv.render import experience_text, full_cv_pdf, page1_fits, reference_page1
from vigie.radar.cli import root

runner = CliRunner()
WEB = '- id: xp.web\n    text: "12 ans en Web."\n'
WITH_XP = MINIMAL.replace("career:", f"experience:\n  {WEB}career:", 1)


def flat_pages(pdf: bytes) -> list[str]:
    reader = PdfReader(io.BytesIO(pdf))
    return [" ".join((page.extract_text() or "").split()) for page in reader.pages]


def without_experience() -> CvSource:
    return CV.model_copy(update={"experience": []})


# --- schéma -------------------------------------------------------------------------------------


def test_the_section_is_optional_and_defaults_to_empty() -> None:
    assert load_cv_text(MINIMAL).experience == []
    assert [item.id for item in CV.experience] == ["xp.prod", "xp.ia"]
    assert CV.experience[0].text_en and CV.experience[1].text_en is None


def test_a_line_has_an_id_a_text_and_an_optional_english_text() -> None:
    cv = load_cv_text(WITH_XP.replace('"12 ans en Web."', '"  12 ans   en Web. "'))
    assert cv.experience[0].text == "12 ans en Web." and cv.experience[0].text_en is None
    for bad in ('text: ""', "extra: 1"):
        with pytest.raises(CvSourceError):
            load_cv_text(WITH_XP.replace('text: "12 ans en Web."', bad))


def test_ids_are_unique_across_the_whole_file() -> None:
    with pytest.raises(CvSourceError, match="identifiants non uniques"):
        load_cv_text(WITH_XP.replace("xp.web", "job.a"))
    with pytest.raises(CvSourceError, match="identifiants non uniques"):
        load_cv_text(WITH_XP.replace(WEB, WEB + '  - id: xp.web\n    text: "Autre."\n'))


def test_lines_are_part_of_the_hash() -> None:
    changed = CV.model_copy(
        update={"experience": [CV.experience[0].model_copy(update={"text": "13 ans."})]}
    )
    assert changed.cv_hash != CV.cv_hash and without_experience().cv_hash != CV.cv_hash
    english = CV.experience[0].model_copy(update={"text_en": "Other."})
    assert CV.model_copy(update={"experience": [english]}).cv_hash != changed.cv_hash


def test_english_text_is_preferred_in_english_only() -> None:
    first, second = CV.experience
    assert experience_text(first, "en").startswith("12 years")
    assert experience_text(first, "fr").startswith("12 ans")
    assert experience_text(second, "en") == second.text  # pas de `text_en` : texte français


# --- rendu --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("language", "title", "career", "first", "second"),
    [
        ("fr", "EXPÉRIENCE", "PARCOURS", "12 ans en développement", "5 ans en conception"),
        ("en", "EXPERIENCE", "CAREER", "12 years building", "5 ans en conception"),
    ],
)
def test_the_section_sits_between_the_summary_and_the_career(
    language: Any, title: str, career: str, first: str, second: str
) -> None:
    page = flat_pages(full_cv_pdf(CV, language))[0]
    positions = [page.index(x) for x in ("Ingénieur data", title, first, second, career)]
    assert positions == sorted(positions)


def test_one_line_per_element_in_the_entered_order() -> None:
    reader = PdfReader(io.BytesIO(full_cv_pdf(CV, "fr")))
    lines = (reader.pages[0].extract_text() or "").splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith("12 ans"))
    assert lines[index + 1].startswith("5 ans")


def test_without_experience_the_section_title_is_absent() -> None:
    page = flat_pages(full_cv_pdf(without_experience(), "fr"))[0]
    assert "EXPÉRIENCE" not in page and "PARCOURS" in page
    assert "## Expérience" not in to_markdown(without_experience(), "fr", reference_page1(CV), [])


def test_lines_are_never_rewritten_and_always_kept() -> None:
    rewritten = draft(headline="Ingénieur", summary=[], skills=[], experience=[])  # aucune ligne
    result = render_draft(rewritten, CV, check(rewritten), cache=LinesCache(None))
    page = flat_pages(result.pdf)[0]
    assert "12 ans en développement d'applications de données" in page
    assert "5 ans en conception d'outils d'IA" in page
    english = draft(
        language="en",
        experience=[{"text": CV.experience[0].text_en, "sources": ["xp.prod"]}],
    )
    page_en = flat_pages(render_draft(english, CV, check(english), cache=LinesCache(None)).pdf)[0]
    assert "12 years building tested and monitored data applications in production." in page_en


def test_markdown_has_the_section_before_the_career() -> None:
    markdown = to_markdown(CV, "fr", reference_page1(CV), [])
    assert markdown.index("## Expérience") < markdown.index("## Parcours")
    assert "- 5 ans en conception d'outils d'IA" in markdown
    english = to_markdown(CV, "en", reference_page1(CV), [])
    assert "## Experience\n\n- 12 years building tested" in english and "## Career" in english


def test_the_report_lists_the_lines() -> None:
    result = render_draft(draft(), CV, check(draft()), cache=LinesCache(None))
    assert [item["sources"] for item in result.report["experience"]] == [["xp.prod"]]
    assert result.report["experience"][0]["text"].startswith("12 ans")
    fallback = render_draft(draft(experience=[]), CV, [], cache=LinesCache(None))
    assert [item["sources"] for item in fallback.report["experience"]] == [["xp.prod"], ["xp.ia"]]
    assert fallback.report["fallbacks"]["experience"] is True


# --- mesure et débordement ----------------------------------------------------------------------


def test_the_page_two_budget_does_not_depend_on_the_lines() -> None:
    with_lines = measure(CV, "fr").budget
    assert measure(without_experience(), "fr").budget == with_lines


def test_a_page_one_that_overflows_because_of_the_lines_is_refused() -> None:
    assert page1_fits(CV, "fr")
    too_many = CV.model_copy(
        update={"experience": [CV.experience[0].model_copy(update={"text": "Ligne. " * 600})]}
    )
    assert not page1_fits(too_many, "fr")


def test_check_refuses_a_page_one_that_overflows(tmp_path: Path) -> None:
    source = tmp_path / "cv.yaml"
    source.write_text(
        EXAMPLE_CV.read_text().replace(
            "5 ans en conception d'outils d'IA : recherche sémantique, RAG, évaluation.",
            "Ligne. " * 600,
        ),
        encoding="utf-8",
    )
    config = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  source: {source}\n",
        with_match=False,
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 1 and "page 1 (fr) : déborde" in result.output
    assert "Ligne." not in result.output


# --- accroche, contexte -------------------------------------------------------------------------


def test_the_summary_may_cite_a_line_but_the_letter_may_not() -> None:
    quoted = draft(
        summary=[{"text": "12 ans en développement d'applications.", "sources": ["xp.prod"]}]
    )
    assert check(quoted) == []
    invented = draft(summary=[{"text": "20 ans en développement.", "sources": ["xp.prod"]}])
    assert found(check(invented)) == {("Dates", "20 ans")}
    unknown = draft(summary=[{"text": "Ingénieur.", "sources": ["xp.inconnue"]}])
    assert ("Sources", "xp.inconnue") in found(check(unknown))
    in_letter = letter(("Paragraphe.", ["xp.prod"]))
    assert ("Sources", "xp.prod") in found(check(in_letter))


def test_context_lists_the_lines_as_read_only_source_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = prepare_environment(tmp_path, monkeypatch)
    out = tmp_path / "ctx.json"
    result = invoke(env, "context", str(env["offers"][0].uid), "--output", str(out))
    assert result.exit_code == 0, result.output
    context = json.loads(out.read_text(encoding="utf-8"))
    assert [item["id"] for item in context["experience"]] == ["xp.prod", "xp.ia"]
    assert context["experience"][0]["text"].startswith("12 ans")

"""Dates non renseignées (spec cv, section 3) : `1970-01` pour un mois, `1970` pour une année."""

import csv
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
from tests.cv.verify_helpers import CV, EXAMPLE_CV, check, draft, found, letter, pick, with_text
from vigie.career.source import CvSourceError, load_cv_text
from vigie.cv.draft_render import render_draft, to_markdown
from vigie.cv.measure import LinesCache
from vigie.cv.render import (
    achievement_view,
    full_cv_pdf,
    period,
    reference_page1,
    shown_month,
    shown_year,
)
from vigie.cv.select import chronological
from vigie.radar.cli import root

runner = CliRunner()
MODELE = next(job for job in CV.career if job.id == "job.modele")
NLP = next(item for item in CV.achievements if item.id == "ach.modele-nlp")


def text_of(pdf: bytes) -> str:
    return " ".join(
        " ".join((page.extract_text() or "").split()) for page in PdfReader(io.BytesIO(pdf)).pages
    )


# --- schéma -------------------------------------------------------------------------------------


def test_the_example_has_unknown_dates_of_each_kind() -> None:
    assert MODELE.start == "1970-01" and NLP.start == "1970-01"
    assert [e.year for e in CV.education].count(1970) == 1
    assert CV.unknown_dates() == 3


def test_job_with_unknown_start_and_no_end_is_refused() -> None:
    text = MINIMAL.replace("start: 2020-01\n    end: 2022-12", "start: 1970-01\n    end: null")
    with pytest.raises(CvSourceError, match="début non renseigné"):
        load_cv_text(text)


def test_achievement_with_unknown_start_and_no_end_is_refused() -> None:
    text = MINIMAL.replace("start: 2021-01\n    end: 2021-06", "start: 1970-01\n    end: null")
    with pytest.raises(CvSourceError, match="début non renseigné"):
        load_cv_text(text)


def test_error_messages_never_contain_the_value() -> None:
    text = MINIMAL.replace("start: 2020-01\n    end: 2022-12", "start: 1970-01\n    end: null")
    with pytest.raises(CvSourceError) as caught:
        load_cv_text(text)
    assert "1970" not in str(caught.value)


def test_start_comparison_is_ignored_when_either_start_is_unknown_but_not_the_end() -> None:
    unknown_job = MINIMAL.replace("start: 2020-01", "start: 1970-01")
    assert load_cv_text(unknown_job.replace("start: 2021-01", "start: 1999-01"))
    unknown_item = MINIMAL.replace("start: 2021-01", "start: 1970-01")
    assert load_cv_text(unknown_item)
    for text in (unknown_job, unknown_item):
        with pytest.raises(CvSourceError, match="fin postérieure"):
            load_cv_text(text.replace("end: 2021-06", "end: 2023-01"))


def test_known_start_before_the_job_is_still_refused() -> None:
    with pytest.raises(CvSourceError, match="début antérieur"):
        load_cv_text(MINIMAL.replace("start: 2021-01", "start: 2019-01"))


def test_the_unknown_value_is_part_of_the_hash() -> None:
    other = load_cv_text(EXAMPLE_CV.read_text().replace("start: 1970-01", "start: 2011-02"))
    assert other.cv_hash != CV.cv_hash


# --- affichage ----------------------------------------------------------------------------------


def test_period_with_unknown_start_reads_until_in_both_languages() -> None:
    assert period("1970-01", "2026-10", "fr") == "jusqu'en oct. 2026"
    assert period("1970-01", "2026-10", "en") == "until Oct 2026"
    assert period("2020-03", None, "fr") == "mars 2020 à aujourd'hui"


def test_shown_values_never_expose_the_convention() -> None:
    assert shown_month("1970-01") == "début non renseigné" and shown_month("2020-02") == "2020-02"
    assert shown_year(1970) is None and shown_year(2012) == 2012


@pytest.mark.parametrize(
    ("language", "job", "item"),
    [
        ("fr", "jusqu'en févr. 2015", "jusqu'en janv. 2012"),
        ("en", "until Feb 2015", "until Jan 2012"),
    ],
)
def test_full_cv_shows_until_and_no_year_for_the_degree(language: Any, job: str, item: str) -> None:
    text = text_of(full_cv_pdf(CV, language))
    assert job in text and item in text and "1970" not in text
    assert "Baccalauréat scientifique — Lycée Exemple" in text
    assert "Lycée Exemple," not in text  # ni virgule ni tiret orphelin
    assert "Diplôme d'ingénieur — École Exemple, 2010" in text  # une année réelle reste affichée


def test_certification_without_year_has_no_orphan_comma() -> None:
    other = load_cv_text(EXAMPLE_CV.read_text().replace("year: 2024", "year: 1970"))
    pdf_text = text_of(full_cv_pdf(other, "fr"))
    assert "AWS Certified Exemple" in pdf_text and "AWS Certified Exemple," not in pdf_text
    markdown = to_markdown(other, "fr", reference_page1(other), [])
    assert "- AWS Certified Exemple\n" in markdown and "1970" not in markdown


def test_markdown_and_draft_pdf_show_until_without_the_convention() -> None:
    result = render_draft(
        draft(achievements=[pick("ach.modele-nlp")]),
        CV,
        check(draft()),
        cache=LinesCache(None),
    )
    assert "(jusqu'en févr. 2015)" in result.markdown
    assert "(jusqu'en janv. 2012)" in result.markdown
    assert "- Baccalauréat scientifique — Lycée Exemple\n" in result.markdown
    assert "1970" not in result.markdown and "1970" not in text_of(result.pdf)


def test_measure_is_computed_on_the_displayed_text() -> None:
    view = achievement_view(CV, NLP, "fr")
    assert "jusqu'en janv. 2012" in view.dates and "1970" not in view.dates
    assert view.title_part().key != achievement_view(CV, NLP, "en").title_part().key


# --- tri ----------------------------------------------------------------------------------------


def test_unknown_start_sorts_last_in_recent_first_and_first_in_oldest_first() -> None:
    by_id = {item.id: item for item in CV.achievements}
    ids = list(by_id)
    assert chronological(ids, by_id, "recent_first")[-1] == "ach.modele-nlp"
    assert chronological(ids, by_id, "oldest_first")[0] == "ach.modele-nlp"


# --- `check`, `lines`, `full` -------------------------------------------------------------------


def test_check_warns_with_a_counter_only(tmp_path: Path) -> None:
    config = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  enabled: true\n  source: {EXAMPLE_CV}\n",
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert "avertissement : 3 dates non renseignées" in result.output
    assert "1970" not in result.output


def test_check_singular_and_none(tmp_path: Path) -> None:
    one = tmp_path / "one.yaml"
    one.write_text(MINIMAL.replace("start: 2020-01", "start: 1970-01"), encoding="utf-8")
    config = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  source: {one}\n",
        with_match=False,
    )
    out = runner.invoke(root, ["cv", "check", "--config", str(config)]).output
    assert "avertissement : 1 date non renseignée" in out and "dates non" not in out
    none = tmp_path / "none.yaml"
    none.write_text(MINIMAL, encoding="utf-8")
    config = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  source: {none}\n",
        with_match=False,
    )
    output = runner.invoke(root, ["cv", "check", "--config", str(config)]).output
    assert "non renseign" not in output


def test_lines_and_full_csv_hide_the_convention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  source: {EXAMPLE_CV}\n",
        with_match=False,
    )
    shown = runner.invoke(root, ["cv", "lines", "--config", str(config)])
    assert "ach.modele-nlp | job.modele | jusqu'en janv. 2012 |" in shown.output
    assert "1970" not in shown.output
    runner.invoke(root, ["cv", "full", "--config", str(config)])
    table = (tmp_path / "out" / "cv" / "lignes-fr.csv").read_text(encoding="utf-8")
    rows = {row["id"]: row for row in csv.DictReader(table.splitlines())}
    assert rows["ach.modele-nlp"]["start"] == "" and rows["ach.modele-nlp"]["end"] == "2012-01"
    assert "1970" not in table


# --- contexte, LLM et vérificateur ---------------------------------------------------------------


def test_context_never_contains_the_convention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = prepare_environment(tmp_path, monkeypatch)
    out = tmp_path / "ctx.json"
    result = invoke(env, "context", str(env["offers"][0].uid), "--output", str(out))
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    ctx = json.loads(text)
    assert "1970" not in text
    modele = next(job for job in ctx["career"] if job["id"] == "job.modele")
    nlp = next(item for item in ctx["achievements"] if item["id"] == "ach.modele-nlp")
    assert modele["start"] == nlp["start"] == "début non renseigné"
    assert modele["end"] == "2015-02"


def test_generated_text_with_the_convention_is_rejected_even_if_it_is_in_the_source() -> None:
    rejected = check(with_text("ach.modele-nlp", "Classification des courriers en 1970."))
    assert ("Dates", "1970") in found(rejected)
    summary = draft(summary=[{"text": "Ingénieur en 1970.", "sources": ["sum.1"]}])
    assert ("Dates", "1970") in found(check(summary))
    paragraph = letter(("Depuis 1970, je construis des systèmes.", ["ach.modele-nlp"]))
    assert ("Dates", "1970") in found(check(paragraph))


def test_an_unknown_start_does_not_authorise_its_year() -> None:
    assert ("Dates", "1970") in found(check(with_text("ach.modele-nlp", "Fait en 1970 et 2012.")))
    assert ("Dates", "2012") not in found(check(with_text("ach.modele-nlp", "Fait en 2012.")))

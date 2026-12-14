"""Résumé et puces des accomplissements (spec cv 1.5, étape 7 ter) : source, rendu, vérificateur,
échec fermé et requête envoyée au LLM."""

from typing import Any

import pytest
import respx

from tests.cv.test_points_layout import HEAD
from tests.cv.test_writer import LLM, env, make_ok, sent, submit, written  # noqa: F401
from tests.cv.verify_helpers import CV, check, draft, found
from vigie.career.source import CvSource, CvSourceError, load_cv_text
from vigie.cv.draft_render import render_draft
from vigie.cv.measure import LinesCache
from vigie.cv.render import achievement_view
from vigie.cv.verify.checks import BULLETS, LENGTH
from vigie.llm.openrouter import CHAT_URL

RAG = "ach.alpha-rag"
B1, B2 = "ach.alpha-rag.1", "ach.alpha-rag.2"
OTHER_BULLET = "ach.alpha-agent.1"


def load(rows: str) -> CvSource:
    return load_cv_text(HEAD + "achievements:\n" + rows)


# --- source --------------------------------------------------------------------------------------


def test_the_old_text_fields_are_refused_with_the_rename() -> None:
    with pytest.raises(CvSourceError, match="renommés « summary » et « summary_en »"):
        load("  - {id: a, job: j, start: 2020-02, title: T, text: x}\n")
    with pytest.raises(CvSourceError, match="renommés"):
        load("  - {id: a, job: j, start: 2020-02, title: T, summary: x, text_en: y}\n")


def test_bullet_ids_are_unique_in_the_whole_file_and_bullets_carry_no_skills() -> None:
    twice = (
        "  - {id: a, job: j, start: 2020-02, title: T, summary: x, bullets: [{id: b, text: u}]}\n"
        "  - {id: c, job: j, start: 2020-02, title: T, summary: x, bullets: [{id: b, text: v}]}\n"
    )
    with pytest.raises(CvSourceError, match="identifiants non uniques"):
        load(twice)
    with pytest.raises(CvSourceError):
        load(
            "  - {id: a, job: j, start: 2020-02, title: T, summary: x,"
            " bullets: [{id: b, text: u, skills: [python]}]}\n"
        )


def test_the_summary_is_required_and_a_bullet_changes_the_hash() -> None:
    with pytest.raises(CvSourceError):
        load("  - {id: a, job: j, start: 2020-02, title: T}\n")
    base = "  - {id: a, job: j, start: 2020-02, title: T, summary: x%s}\n"
    with_bullet = load(base % ", bullets: [{id: b, text: u}]")
    assert with_bullet.cv_hash != load(base % "").cv_hash
    changed = load(base % ", bullets: [{id: b, text: w}]")
    assert changed.cv_hash != with_bullet.cv_hash


# --- présentation « Titre / Client (dates) » -----------------------------------------------------


def title_line(cv: CvSource, item: Any, language: Any) -> str:
    view = achievement_view(cv, item, language)
    client = f" / {view.client}" if view.client else ""
    return f"{view.title}{client} ({view.dates})"


def test_title_line_shows_title_client_and_dates_in_both_languages() -> None:
    cv = load_cv_text(
        HEAD.replace("employer: E", "employer: E, description: Mission pour C")
        + "achievements:\n"
        + "  - {id: a, job: j, start: 2020-02, end: 2021-03, title: T, client: C, summary: x}\n"
        "  - {id: b, job: j, start: 2020-02, title: T, summary: x}\n"
        "  - {id: c, job: j, start: 1970-01, end: 2012-01, title: T, summary: x}\n"
    )
    a, b, c = cv.achievements
    assert title_line(cv, a, "fr") == "T / C (févr. 2020 à mars 2021)"
    assert title_line(cv, a, "en") == "T / C (Feb 2020 to Mar 2021)"
    assert title_line(cv, b, "fr") == "T (févr. 2020 à aujourd'hui)"
    assert title_line(cv, b, "en") == "T (Feb 2020 to present)"
    assert title_line(cv, c, "fr") == "T (jusqu'en janv. 2012)"
    assert title_line(cv, c, "en") == "T (until Jan 2012)"


# --- vérificateur --------------------------------------------------------------------------------


def with_bullets(*bullets: dict[str, Any], summary: str | None = None) -> Any:
    choice = {"source": RAG, "title": None, "summary": summary, "bullets": list(bullets)}
    return draft(achievements=[choice])


def test_a_draft_may_keep_only_some_bullets_or_none() -> None:
    assert check(with_bullets({"source": B2, "text": None})) == []
    assert check(with_bullets()) == []


def test_a_bullet_of_another_achievement_or_twice_is_rejected() -> None:
    other = with_bullets({"source": OTHER_BULLET, "text": None})
    assert found(check(other)) == {(BULLETS, OTHER_BULLET)}
    twice = with_bullets({"source": B1, "text": None}, {"source": B1, "text": None})
    assert found(check(twice)) == {(BULLETS, B1)}


def test_a_bullet_is_condensed_within_its_own_source_only() -> None:
    ok = with_bullets({"source": B1, "text": "Temps de réponse divisé par 3."})
    assert check(ok) == []
    long = with_bullets({"source": B1, "text": "mot " * 60})
    assert any(control == LENGTH for control, _ in found(check(long)))
    invented = with_bullets({"source": B1, "text": "Réduit les coûts de 73 %."})
    assert any(control == "Chiffres" for control, _ in found(check(invented)))


def test_the_summary_may_use_the_bullets_as_sources() -> None:
    item = next(i for i in CV.achievements if i.id == RAG)
    text = item.bullets[0].text
    assert check(with_bullets(summary=text)) == []


# --- échec fermé ---------------------------------------------------------------------------------


def render(d: Any) -> Any:
    return render_draft(d, CV, check(d), cache=LinesCache(None))


def test_rejected_bullets_are_dropped_and_rejected_condensations_replaced_by_the_source() -> None:
    d = with_bullets(
        {"source": OTHER_BULLET, "text": None},
        {"source": B1, "text": "Moteur RAG sur 99 000 documents."},
        {"source": B2, "text": None},
        {"source": B2, "text": None},
    )
    result = render(d)
    entry = result.report["achievements"][0]
    assert entry["bullets"] == [B1, B2]
    assert "99 000" not in result.markdown
    source = next(i for i in CV.achievements if i.id == RAG).bullets[0].text
    assert f"- {source}" in result.markdown
    assert result.report["reformulations"]["replaced_by_source"] == 1


def test_bullets_are_rendered_in_source_order_with_the_condensed_text() -> None:
    d = with_bullets(
        {"source": B2, "text": None}, {"source": B1, "text": "Temps de réponse divisé par 3."}
    )
    result = render(d)
    assert result.report["achievements"][0]["bullets"] == [B1, B2]
    assert result.report["achievements"][0]["reformulated"] is True
    assert "- Temps de réponse divisé par 3." in result.markdown
    lines = result.markdown.splitlines()
    assert lines.index("- Temps de réponse divisé par 3.") < max(
        i for i, line in enumerate(lines) if line.startswith("- ")
    )
    assert (
        "### Moteur de recherche documentaire RAG / Alpha Industrie (févr. 2024 à sept. 2024)"
        in lines
    )


def test_an_omitted_achievement_with_bullets_is_shown_in_full_when_pinned() -> None:
    d = with_bullets()
    result = render(d)
    assert result.report["achievements"][0]["bullets"] == []
    assert "page2" in result.report


# --- requête envoyée au LLM ---------------------------------------------------------------------


@respx.mock
def test_the_llm_request_contains_all_achievements_and_all_bullets(env: dict[str, Any]) -> None:  # noqa: F811
    route = respx.post(CHAT_URL).mock(return_value=submit(written()))
    assert make_ok(env).exit_code in (0, 6)
    user = sent(route)[0]["messages"][1]["content"]
    for item in CV.achievements:
        assert item.id in user
        for bullet in item.bullets:
            assert bullet.id in user and bullet.text.split()[0] in user


def test_a_duplicate_bullet_is_rendered_once_even_without_rejections() -> None:
    d = with_bullets({"source": B1, "text": None}, {"source": B1, "text": None})
    result = render_draft(d, CV, [], cache=LinesCache(None))
    assert result.report["achievements"][0]["bullets"] == [B1]

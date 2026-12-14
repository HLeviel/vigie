"""Intitulés multiples des accomplissements (spec cv 1.10) : contrôle « Intitulés » du
vérificateur et faits de l'accomplissement."""

from typing import Any

import pytest

from tests.cv.verify_helpers import CV, EXAMPLE_CV, check, draft, found, pick
from vigie.career.source import load_cv_text
from vigie.cv.verify import verify_draft
from vigie.cv.verify.checks import TITLES

RAG = "ach.alpha-rag"
T_ASSISTANT = "ach.alpha-rag.t-assistant"
T_SEARCH = "ach.alpha-rag.t-search"
T_OTHER = "ach.alpha-agent.t-llm"


def titled(title: str | None, source: str = RAG, **changes: Any) -> Any:
    return draft(achievements=[{**pick(source), "title": title}], **changes)


# --- vérificateur --------------------------------------------------------------------------------


@pytest.mark.parametrize("title", [None, RAG, T_ASSISTANT, T_SEARCH])
def test_null_the_achievement_id_or_one_of_its_titles_is_accepted(title: str | None) -> None:
    assert check(titled(title)) == []


@pytest.mark.parametrize(
    "title", [T_OTHER, "ach.alpha-agent", "ach.alpha-rag.1", "inconnu", "offer"]
)
def test_a_title_of_another_achievement_or_unknown_is_rejected(title: str) -> None:
    assert found(check(titled(title))) == {(TITLES, title)}
    (rejection,) = check(titled(title))
    assert rejection.path == "achievements[0].title"


def test_a_key_achievement_title_is_checked_too() -> None:
    d = draft(
        layout="key_first",
        key_achievements=[{**pick(RAG), "title": T_OTHER}],
        achievements=[],
    )
    assert [(r.path, r.control) for r in check(d)] == [("key_achievements[0].title", TITLES)]


def test_every_title_counts_as_a_fact_of_the_achievement() -> None:
    summary = "Moteur RAG sur 77 000 documents techniques."
    text = EXAMPLE_CV.read_text().replace("Recherche sémantique sur 40 000", "Recherche sur 77 000")
    other = load_cv_text(text)
    reformulated = draft(achievements=[pick(RAG, summary=summary)])
    # le nombre n'existe que dans un intitulé alternatif : il compte comme fait de l'accomplissement
    assert verify_draft(reformulated, other) == []
    assert "Chiffres" in {r.control for r in verify_draft(reformulated, CV)}
    english = EXAMPLE_CV.read_text().replace(
        '"RAG document search engine"', '"RAG engine for 88 teams"'
    )
    d = draft(achievements=[pick(RAG, summary="Moteur RAG pour 88 équipes.")])
    assert verify_draft(d, load_cv_text(english)) == []

"""Intitulés multiples (spec cv 1.10) : mise en page avec l'intitulé choisi, rendu en PDF et en
Markdown (français et anglais), échec fermé vers l'intitulé par défaut."""

from dataclasses import replace
from typing import Any

import pytest

from tests.cv.test_draft_render import pages
from tests.cv.test_titles import RAG, T_ASSISTANT, T_OTHER, T_SEARCH, titled
from tests.cv.verify_helpers import CV, EXAMPLE_CV, check
from vigie.career.source import load_cv_text
from vigie.cv.draft_render import layout_feedback, render_draft
from vigie.cv.render import RenderError, title_choices, title_text
from vigie.cv.verify.checks import TITLES

# --- mise en page : l'intitulé choisi est mesuré --------------------------------------------------


LONG = " ".join(["intitulé"] * 40)


def long_title_cv() -> Any:
    return load_cv_text(
        EXAMPLE_CV.read_text().replace("Recherche sémantique sur 40 000 documents", LONG)
    )


def test_the_layout_feedback_measures_the_chosen_title() -> None:
    cv = long_title_cv()
    default = layout_feedback(titled(None), cv)
    chosen = layout_feedback(titled(T_SEARCH), cv)
    assert chosen.lines[RAG] > default.lines[RAG]
    assert layout_feedback(titled(T_ASSISTANT), cv).lines[RAG] == default.lines[RAG]


# --- rendu : intitulé choisi, langue, échec fermé -----------------------------------------------


def rendered(d: Any, rejections: Any = None, cv: Any = CV) -> Any:
    return render_draft(d, cv, rejections or [])


def test_title_texts_follow_the_language() -> None:
    item = next(a for a in CV.achievements if a.id == RAG)
    assert title_choices(item, "fr")[0] == (RAG, "Moteur de recherche documentaire RAG")
    assert title_choices(item, "en") == [
        (RAG, "RAG document search engine"),
        (T_ASSISTANT, "Technical documentation assistant"),
        (T_SEARCH, "Recherche sémantique sur 40 000 documents"),  # pas de text_en : texte français
    ]
    assert title_text(item, None, "fr") == "Moteur de recherche documentaire RAG"
    with pytest.raises(KeyError):
        title_text(item, T_OTHER, "fr")


@pytest.mark.parametrize(
    ("language", "title", "expected"),
    [
        ("fr", None, "Moteur de recherche documentaire RAG"),
        ("fr", T_ASSISTANT, "Assistant de documentation technique"),
        ("en", None, "RAG document search engine"),
        ("en", T_ASSISTANT, "Technical documentation assistant"),
        ("en", T_SEARCH, "Recherche sémantique sur 40 000 documents"),
    ],
)
def test_the_chosen_title_is_rendered_in_pdf_and_markdown(
    language: str, title: str | None, expected: str
) -> None:
    result = rendered(titled(title, language=language))
    assert expected in result.markdown
    assert expected in " ".join(" ".join(pages(result.pdf)).split())


def test_a_rejected_title_is_replaced_by_the_default_title() -> None:
    d = titled(T_OTHER)
    result = rendered(d, check(d))
    markdown = result.markdown
    assert "Moteur de recherche documentaire RAG" in markdown
    assert "Application LLM pour les techniciens" not in markdown
    assert [(r.control, r.element) for r in result.rejections] == [(TITLES, T_OTHER)]


def test_without_a_title_choice_the_default_title_is_used() -> None:
    assert "Moteur de recherche documentaire RAG" in rendered(titled(None)).markdown
    assert "Moteur de recherche documentaire RAG" in rendered(titled(RAG)).markdown


# --- clients : recopiés depuis cv.yaml, jamais générés --------------------------------------------


def test_every_client_of_the_final_cv_comes_from_the_reference_cv() -> None:
    from vigie.cv.draft_render import ensure_clients_from_source
    from vigie.cv.render import all_views

    views = all_views(CV, "fr")
    assert any(v.client for v in views)
    ensure_clients_from_source(CV, views)  # ne lève rien
    forged = [*views, replace(views[0], client="Client Inventé SA")]
    with pytest.raises(RenderError, match="client absent du CV de référence") as error:
        ensure_clients_from_source(CV, forged)
    assert "Inventé" not in str(error.value)


def test_a_client_missing_from_the_job_description_is_rendered_from_the_source() -> None:
    text = EXAMPLE_CV.read_text().replace(
        "(clients : Alpha Industrie, Beta Santé, Gamma Logistique, Delta Énergie)", ""
    )
    cv = load_cv_text(text)
    assert "Alpha Industrie" not in " ".join(j.description for j in cv.career)
    result = render_draft(titled(None), cv, [])
    assert "Alpha Industrie" in result.markdown

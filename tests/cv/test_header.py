"""En-tête du CV (spec cv, section 8) : liens courts, cible complète, retour à la ligne."""

import io
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from tests.cv.make_helpers import invoke, prepare_environment
from tests.cv.verify_helpers import CV, check, draft
from vigie.career.source import CvSource
from vigie.cv.draft_render import render_draft, to_markdown
from vigie.cv.measure import LinesCache
from vigie.cv.render import (
    full_cv_pdf,
    header_items,
    link_target,
    page1_fits,
    reference_page1,
    short_link,
)

GITHUB, LINKEDIN = "github.com/exemple", "linkedin.com/in/camille-exemple"
LONG = [
    f"https://www.exemple-tres-long-{n}.example.org/profil/camille-exemple-{n}/" for n in range(4)
]


def with_links(*links: str) -> CvSource:
    identity = CV.identity.model_copy(update={"links": list(links)})
    return CV.model_copy(update={"identity": identity})


def targets(pdf: bytes) -> list[str]:
    reader = PdfReader(io.BytesIO(pdf))
    found: list[str] = []
    for annotation in reader.pages[0].get("/Annots") or []:
        action = annotation.get_object().get("/A")
        if action is not None and "/URI" in action:
            found.append(str(action["/URI"]))
    return found


def header_lines(pdf: bytes) -> list[str]:
    """Lignes de la page 1 entre le titre et l'accroche : l'en-tête."""
    text = (PdfReader(io.BytesIO(pdf)).pages[0].extract_text() or "").splitlines()
    return text[2 : next(i for i, line in enumerate(text) if line.startswith("Ingénieur data"))]


# --- forme courte et cible -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("link", "short", "target"),
    [
        ("https://www.linkedin.com/in/camille/", "linkedin.com/in/camille", None),
        ("http://github.com/exemple", "github.com/exemple", None),
        ("HTTPS://WWW.Example.org/a/b//", "Example.org/a/b", None),
        ("github.com/exemple", "github.com/exemple", "https://github.com/exemple"),
        ("www.exemple.fr", "exemple.fr", "https://www.exemple.fr"),
        ("ftp://exemple.fr/x", "ftp://exemple.fr/x", None),
        ("https://", "https://", None),
    ],
)
def test_short_form_and_full_target(link: str, short: str, target: str | None) -> None:
    assert short_link(link) == short
    assert link_target(link) == (target or link)


def test_header_items_keep_the_entered_order_and_every_link() -> None:
    items = header_items(CV.identity)
    assert [item["text"] for item in items] == [
        "camille@example.com",
        "+33 6 00 00 00 00",
        "Lyon",
        GITHUB,
        LINKEDIN,
    ]
    assert [item["url"] for item in items[:3]] == [None, None, None]
    assert [item["url"] for item in items[3:]] == [
        "https://github.com/exemple",
        "https://www.linkedin.com/in/camille-exemple",
    ]
    reversed_links = CV.identity.model_copy(update={"links": CV.identity.links[::-1]})
    assert [i["text"] for i in header_items(reversed_links)][3:] == [LINKEDIN, GITHUB]
    blank = CV.identity.model_copy(update={"links": ["  ", "https://a.example/"]})
    assert [i["text"] for i in header_items(blank)][3:] == ["a.example"]


# --- PDF ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["fr", "en"])
def test_pdf_shows_short_links_and_targets_the_full_url(language: Any) -> None:
    pdf = full_cv_pdf(CV, language)
    header = " ".join(header_lines(pdf))
    assert GITHUB in header and LINKEDIN in header and header.index(GITHUB) < header.index(LINKEDIN)
    assert "https://" not in header and "www." not in header
    assert targets(pdf) == [
        "https://github.com/exemple",
        "https://www.linkedin.com/in/camille-exemple",
    ]


@pytest.mark.parametrize("language", ["fr", "en"])
def test_the_line_breaks_between_two_elements_never_inside_one(language: Any) -> None:
    cv = with_links(*LONG)
    lines = header_lines(full_cv_pdf(cv, language))
    assert len(lines) >= 2  # l'en-tête a bien dû passer à la ligne
    elements = [item["text"] for item in header_items(cv.identity)]
    for element in elements:
        assert sum(element in line for line in lines) == 1  # entier, sur une seule ligne
    assert targets(full_cv_pdf(cv, language)) == [link_target(link) for link in LONG]


def test_the_header_wraps_are_counted_in_the_page_one_measure() -> None:
    assert page1_fits(CV, "fr")
    crowded = with_links(*[f"https://exemple-{n}.example.org/" + "x" * 60 for n in range(400)])
    assert not page1_fits(crowded, "fr")


def test_draft_pdf_has_the_same_header() -> None:
    result = render_draft(draft(), CV, check(draft()), cache=LinesCache(None))
    assert targets(result.pdf) == targets(full_cv_pdf(CV, "fr"))
    assert header_lines(result.pdf) == header_lines(full_cv_pdf(CV, "fr"))


# --- Markdown -----------------------------------------------------------------------------------


def test_markdown_header_has_short_links_with_the_full_target() -> None:
    markdown = to_markdown(CV, "fr", reference_page1(CV), [])
    line = markdown.splitlines()[4]
    assert line == (
        "camille@example.com · +33 6 00 00 00 00 · Lyon · "
        "[github.com/exemple](https://github.com/exemple) · "
        "[linkedin.com/in/camille-exemple](https://www.linkedin.com/in/camille-exemple)"
    )


def test_markdown_escapes_the_text_and_encodes_the_target() -> None:
    cv = with_links("https://exemple.org/a_b (x)<y>")
    line = to_markdown(cv, "fr", reference_page1(cv), []).splitlines()[4]
    assert "[exemple.org/a\\_b (x)\\<y\\>](https://exemple.org/a_b%20%28x%29%3Cy%3E)" in line


def test_markdown_header_without_contact() -> None:
    identity = CV.identity.model_copy(
        update={"email": None, "phone": None, "location": None, "links": []}
    )
    cv = CV.model_copy(update={"identity": identity})
    lines = to_markdown(cv, "fr", reference_page1(cv), []).splitlines()
    assert lines[:4] == ["# Camille Exemple", "", "Ingénieur IA", ""]
    assert lines[4].startswith("Ingénieur data") and "·" not in lines[4]


# --- confidentialité ------------------------------------------------------------------------------


def test_links_are_never_in_the_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = prepare_environment(tmp_path, monkeypatch)
    out = tmp_path / "ctx.json"
    result = invoke(env, "context", str(env["offers"][0].uid), "--output", str(out))
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8").lower()
    for private in ("github.com", "linkedin.com", "camille-exemple", "https://www.", "camille"):
        assert private not in text

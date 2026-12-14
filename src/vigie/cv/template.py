"""Gabarit complet (niveau 2, section 8 de la spec ``cv``) : contrôle du contrat et copie.

``check_template`` compile le gabarit choisi dans les quatre modes (``full``, ``page1``,
``measure``, ``draft``) et vérifie la présence et la forme de chaque marque ``<m>`` ; un gabarit
non conforme est refusé, sans repli sur le gabarit livré. Le CV fictif sert d'abord : les messages
de Typst, qui peuvent citer les données, ne sont repris que pour lui.
"""

import io
from datetime import date
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from vigie.career.source import CvSource, load_cv_file
from vigie.cv.letter import letter_pdf
from vigie.cv.render import (
    AchievementView,
    Language,
    RenderError,
    Section,
    all_views,
    build_inputs,
    compile_pdf,
    query_marks,
)
from vigie.cv.schema import LetterParagraph
from vigie.cv.verify import OfferInfo
from vigie.files import write_private

EXAMPLE_CV = Path(__file__).parent / "templates" / "cv.example.yaml"
REFERENCE_FILES = ("cv.typ", "letter.typ")
BUDGET_KEYS = ("activities-pt", "body-pt", "gap-pt", "part-gap-pt", "title-pt", "line-pt")


class TemplateError(Exception):
    """Gabarit non conforme au contrat. Le message ne contient des données que fictives."""


def example_cv() -> CvSource:
    """CV fictif livré avec le paquet, copie unique lue par ``check`` et ``eval`` (identique à
    ``config/cv.example.yaml``, copie pour l'utilisateur)."""
    return load_cv_file(EXAMPLE_CV)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _one(marks: list[dict[str, object]], kind: str, mode: str) -> dict[str, object]:
    found = [m for m in marks if m.get("kind") == kind]
    if len(found) != 1:
        raise TemplateError(
            f"mode {mode} : marque {kind!r} attendue une fois, {len(found)} trouvée(s)"
        )
    return found[0]


def _page(mark: dict[str, object], mode: str, kind: str) -> int:
    page = mark.get("page")
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise TemplateError(f"mode {mode} : marque {kind!r} sans numéro de page valide")
    return page


def _marks(inputs: dict[str, str], mode: str, detail: bool) -> list[dict[str, object]]:
    try:
        return [dict(m) for m in query_marks(inputs, detail=detail)]
    except RenderError as exc:
        raise TemplateError(f"mode {mode} : {exc}") from None


def _check_measure(
    cv: CvSource, language: Language, views: list[AchievementView], detail: bool
) -> None:
    parts = [part for view in views for part in view.parts()]
    marks = _marks(build_inputs(cv, language, "measure", [], parts=parts), "measure", detail)
    heights = {m.get("key"): m.get("height-pt") for m in marks if m.get("kind") == "part"}
    for part in parts:
        if not _is_number(heights.get(part.key)):
            raise TemplateError("mode measure : marque 'part' absente ou sans `height-pt`")
    budget = _one(marks, "budget", "measure")
    for key in BUDGET_KEYS:
        if not _is_number(budget.get(key)):
            raise TemplateError(f"mode measure : marque 'budget' sans `{key}`")


def _check_overflow(mark: dict[str, object], mode: str) -> None:
    """``overflow-pt`` est facultatif ; s'il est présent, c'est un nombre positif ou nul."""
    overflow = mark.get("overflow-pt")
    if overflow is not None and not (_is_number(overflow) and float(overflow) >= 0):  # type: ignore[arg-type]
        raise TemplateError(f"mode {mode} : marque 'page1-end' avec un `overflow-pt` invalide")


def _check_page1(cv: CvSource, language: Language, mode: str, detail: bool) -> None:
    marks = _marks(build_inputs(cv, language, "page1", []), mode, detail)
    mark = _one(marks, "page1-end", mode)
    _page(mark, mode, "page1-end")
    _check_overflow(mark, mode)


def _check_draft(
    cv: CvSource, language: Language, views: list[AchievementView], detail: bool
) -> None:
    sections = [Section("Réalisations", tuple(views))]
    marks = _marks(build_inputs(cv, language, "draft", [], sections=sections), "draft", detail)
    _page(_one(marks, "page1-end", "draft"), "draft", "page1-end")
    placed = {m.get("id"): m for m in marks if m.get("kind") == "placed"}
    for view in views:
        if view.id not in placed:
            raise TemplateError("mode draft : marque 'placed' absente pour un accomplissement")
        _page(placed[view.id], "draft", "placed")
    end = _one(marks, "end", "draft")
    if not (isinstance(end.get("pages"), int) and _is_number(end.get("free-pt"))):
        raise TemplateError("mode draft : marque 'end' sans `pages` ou `free-pt`")


def _pdf(inputs: dict[str, str], mode: str, detail: bool) -> bytes:
    try:
        return compile_pdf(inputs, detail=detail)
    except RenderError as exc:
        raise TemplateError(f"mode {mode} : {exc}") from None


def pdf_text(pdf: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(pdf))
        return " ".join(" ".join((page.extract_text() or "").split()) for page in reader.pages)
    except (PyPdfError, ValueError):
        return ""


def text_is_ordered(cv: CvSource, language: Language, pdf: bytes) -> bool:
    """Texte du PDF non vide et dans l'ordre des données : nom, titre, emploi, accomplissement."""
    text = pdf_text(pdf)
    expected = [
        cv.identity.name,
        cv.career[0].title if cv.career else "",
        *(item.title for item in cv.achievements[:1]),
    ]
    position = -1
    for needle in (" ".join(e.split()) for e in expected if e):
        found = text.find(needle, position + 1)
        if found < 0:
            return False
        position = found
    return bool(text)


def check_cv_template(cv: CvSource, language: Language, *, fictive: bool) -> bool:
    """Quatre modes sur ``cv`` ; renvoie faux si le texte du PDF est vide ou désordonné."""
    views = all_views(cv, language)
    _check_measure(cv, language, views, fictive)
    _check_page1(cv, language, "page1", fictive)
    _check_draft(cv, language, views, fictive)
    full = build_inputs(cv, language, "full", views)
    _page(_one(_marks(full, "full", fictive), "page1-end", "full"), "full", "page1-end")
    return text_is_ordered(cv, language, _pdf(full, "full", fictive))


def check_letter_template(cv: CvSource, language: Language) -> None:
    """Compile la lettre sur le CV fictif ; un PDF vide est refusé."""
    paragraph = LetterParagraph(text="Paragraphe fictif.", sources=[cv.achievements[0].id])
    try:
        pdf = letter_pdf(
            cv,
            language,
            [paragraph],
            OfferInfo("Poste fictif", "Société"),
            date(2026, 1, 1),
            detail=True,
        )
    except RenderError as exc:
        raise TemplateError(f"lettre : {exc}") from None
    if not pdf_text(pdf):
        raise TemplateError("lettre : PDF sans texte extractible")


def copy_reference(output: Path) -> list[Path]:
    """Copie les gabarits de référence et le rappel du contrat ; n'écrase jamais un fichier."""
    source = Path(__file__).parent / "templates"
    names = [*REFERENCE_FILES, "README.md"]
    existing = [name for name in names if (output / name).exists()]
    if existing:
        raise TemplateError("fichier(s) déjà présent(s), non écrasé(s) : " + ", ".join(existing))
    output.mkdir(parents=True, exist_ok=True)
    written = []
    for name in names:
        target = output / name
        try:
            write_private(
                target,
                (source / ("template-readme.md" if name == "README.md" else name)).read_bytes(),
                exclusive=True,
            )
        except FileExistsError:
            raise TemplateError(f"fichier déjà présent, non écrasé : {name}") from None
        written.append(target)
    return written

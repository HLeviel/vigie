"""Rendu de la lettre de motivation (spec cv, section 8) : PDF Typst et Markdown.

Le LLM ne rédige que les paragraphes, vérifiés. Le nom, les coordonnées, le lieu et la date,
l'objet, la formule d'appel et la formule de politesse sont posés ici, à partir de ``identity`` et
de l'offre : ils ne passent jamais par le LLM et ne peuvent donc pas être inventés ou détournés.
"""

import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import typst

from vigie.career.source import CvSource
from vigie.cv import theme
from vigie.cv.draft_render import slug
from vigie.cv.markdown import escape, markdown_contact
from vigie.cv.render import Language, RenderError, header_items
from vigie.cv.schema import LetterParagraph
from vigie.cv.verify import OfferInfo

LETTER_TEMPLATE = Path(__file__).parent / "templates" / "letter.typ"


def active_letter_template() -> Path:
    """Gabarit de la lettre : ``cv.letter_template`` s'il est réglé, sinon le gabarit livré."""
    return theme.current().letter_template or LETTER_TEMPLATE


TEXTS: dict[str, dict[str, str]] = {
    "fr": {
        "subject": "Objet : candidature au poste de {title}",
        "salutation": "Madame, Monsieur,",
        "closing": "Je vous prie d'agréer, Madame, Monsieur, l'expression de mes salutations "
        "distinguées.",
    },
    "en": {
        "subject": "Subject: application for the {title} position",
        "salutation": "Dear Hiring Team,",
        "closing": "Sincerely,",
    },
}


def letter_stem(company: str, today: date) -> str:
    return f"lettre-{slug(company)}-{today.isoformat()}"


def long_date(day: date, language: Language) -> str:
    """Date en toutes lettres : « 8 décembre 2026 » ou « December 8, 2026 »."""
    if language == "fr":
        months = (
            "janvier février mars avril mai juin juillet août septembre octobre novembre décembre"
        )
        return f"{day.day} {months.split()[day.month - 1]} {day.year}"
    names = "January February March April May June July August September October November December"
    return f"{names.split()[day.month - 1]} {day.day}, {day.year}"


def _dateline(cv: CvSource, language: Language, today: date) -> str:
    when = long_date(today, language)
    place = cv.identity.location
    if not place:
        return when
    return f"{place}, le {when}" if language == "fr" else f"{place}, {when}"


def _fields(
    cv: CvSource,
    language: Language,
    paragraphs: Sequence[LetterParagraph],
    offer: OfferInfo,
    today: date,
) -> dict[str, Any]:
    texts = TEXTS[language]
    return {
        "lang": language,
        "font": theme.current().theme.font,
        "name": cv.identity.name,
        "contact": header_items(cv.identity),
        "dateline": _dateline(cv, language, today),
        "company": offer.company or None,
        "subject": texts["subject"].format(title=offer.title.strip()),
        "salutation": texts["salutation"],
        "paragraphs": [paragraph.text for paragraph in paragraphs],
        "closing": texts["closing"],
    }


def letter_pdf(
    cv: CvSource,
    language: Language,
    paragraphs: Sequence[LetterParagraph],
    offer: OfferInfo,
    today: date,
    *,
    detail: bool = False,
) -> bytes:
    data = json.dumps(_fields(cv, language, paragraphs, offer, today), ensure_ascii=False)
    template = active_letter_template()
    try:
        return typst.compile(
            template,
            root=template.parent,
            sys_inputs={"data": data},
            ignore_system_fonts=True,
            font_paths=theme.font_paths(),
        )
    except (typst.TypstError, RuntimeError) as exc:
        message = "compilation Typst impossible (lettre : gabarit ou données)"
        raise RenderError(
            f"{message} : {' '.join(str(exc).split())[:300]}" if detail else message
        ) from None


def letter_markdown(
    cv: CvSource,
    language: Language,
    paragraphs: Sequence[LetterParagraph],
    offer: OfferInfo,
    today: date,
) -> str:
    fields = _fields(cv, language, paragraphs, offer, today)
    contact = " · ".join(markdown_contact(item) for item in fields["contact"])
    out = [f"**{escape(fields['name'])}**"]
    if contact:
        out += ["", contact]
    out += ["", escape(fields["dateline"])]
    if fields["company"]:
        out += ["", escape(fields["company"])]
    out += ["", f"**{escape(fields['subject'])}**", "", fields["salutation"], ""]
    for text in fields["paragraphs"]:
        out += [escape(text), ""]
    out += [fields["closing"], "", escape(fields["name"])]
    return "\n".join(out) + "\n"

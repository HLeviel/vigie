"""Aides communes aux tests du vérificateur : brouillons écrits à la main sur le CV fictif."""

from pathlib import Path
from typing import Any

from vigie.cv.schema import Draft
from vigie.cv.source import CvSource, load_cv_file
from vigie.cv.verify import OfferInfo, Rejection, verify_draft

EXAMPLE_CV = Path(__file__).parents[2] / "config" / "cv.example.yaml"
CV: CvSource = load_cv_file(EXAMPLE_CV)
OFFER = OfferInfo(title="Ingénieur IA", company="Acme Robotics", location="Lyon")


def draft(**changes: Any) -> Draft:
    base: dict[str, Any] = {
        "offer_uid": "abc123",
        "cv_hash": CV.cv_hash,
        "language": "fr",
        "headline": "Ingénieur IA",
        "summary": [{"text": "Ingénieur data et IA.", "sources": ["sum.1"]}],
        "experience": [
            {
                "text": CV.experience[0].text,
                "sources": ["xp.prod"],
            }
        ],
        "education": ["edu.1", "edu.2"],
        "certifications": ["cert.1"],
        "highlights": {"jobs": ["job.freelance"], "terms": ["santé"]},
        "skills": [{"group": "IA", "items": ["rag", "embeddings"]}],
        "layout": "chronological",
        "key_achievements": [],
        "achievements": [{"source": "ach.alpha-rag", "text": None}],
        "letter": [],
        "gaps": [],
        "rationale": "",
    }
    return Draft.model_validate(base | changes)


def with_text(source: str, text: str, key: bool = False) -> Draft:
    """Brouillon d'un accomplissement reformulé."""
    choice = [{"source": source, "text": text}]
    if key:
        return draft(layout="key_first", key_achievements=choice, achievements=[])
    return draft(achievements=choice)


def letter(*paragraphs: tuple[str, list[str]]) -> Draft:
    return draft(letter=[{"text": t, "sources": s} for t, s in paragraphs])


def check(d: Draft, **options: Any) -> list[Rejection]:
    options.setdefault("offer", OFFER)
    return verify_draft(d, CV, **options)


def found(rejections: list[Rejection]) -> set[tuple[str, str]]:
    return {(r.control, r.element) for r in rejections}

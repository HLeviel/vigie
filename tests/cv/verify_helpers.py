"""Aides communes aux tests du vérificateur : brouillons écrits à la main sur le CV fictif."""

from pathlib import Path
from typing import Any

from vigie.career.source import CvSource, load_cv_file
from vigie.cv.schema import Draft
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
        "achievements": [pick("ach.alpha-rag")],
        "letter": [],
        "gaps": [],
        "rationale": "",
    }
    return Draft.model_validate(base | changes)


def pick(source: str, summary: str | None = None) -> dict[str, Any]:
    """Choix d'un accomplissement : résumé (condensé ou source) et toutes ses puces, sources."""
    item = next((a for a in CV.achievements if a.id == source), None)
    bullets = [{"source": b.id, "text": None} for b in item.bullets] if item else []
    return {"source": source, "title": None, "summary": summary, "bullets": bullets}


def with_text(source: str, text: str, key: bool = False) -> Draft:
    """Brouillon d'un accomplissement reformulé."""
    choice = [pick(source, summary=text)]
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

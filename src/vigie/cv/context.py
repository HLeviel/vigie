"""Contexte de rédaction d'une offre (section 4 de la spec ``cv``) : détection de langue et JSON.

Le contexte est la seule entrée de la rédaction. Il contient l'offre
(balisée comme **non fiable**), l'évaluation de ``match`` si elle existe, le parcours en lecture
seule, tous les accomplissements avec leurs lignes mesurées et leur rang de pertinence, le budget
de la page 2 et la sélection de base proposée à titre indicatif, les sources de l'accroche et des
compétences, et les contraintes de la lettre. Le bloc ``identity`` n'y figure jamais.
"""

import json
import re
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from vigie.career.source import CvSource
from vigie.cv.config import CvConfig
from vigie.cv.measure import Measures
from vigie.cv.relevance import Relevance
from vigie.cv.render import (
    Language,
    achievement_summary,
    bullet_text,
    experience_text,
    shown_month,
    title_choices,
    year_for_llm,
)
from vigie.cv.select import Selection
from vigie.cv.verify.checks import MAX_EXPERIENCE_WORDS
from vigie.match.scoring import ScoreDetails
from vigie.match.text import clean_text, truncate
from vigie.radar.models import Offer
from vigie.radar.normalize import strip_accents

MAX_OFFER_CHARS = 8000  # description tronquée dans le contexte (caractères)
DESCRIPTION_COMPLETE = "complète"  # description complète fournie (spec radar 1.8, section 6 bis)
DESCRIPTION_EXTRACT = "extrait"  # extrait de la source


def description_kind(offer: Offer) -> str:
    """``complète`` si la description d'usage est une description fournie, sinon ``extrait``."""
    return DESCRIPTION_COMPLETE if offer.has_full_description else DESCRIPTION_EXTRACT


MIN_FUNCTION_WORDS = 5  # en dessous, la détection n'est pas fiable : français
ENGLISH_SHARE = 0.6  # part de mots outils anglais au-delà de laquelle l'offre est anglaise

_FRENCH = frozenset(
    "le la les un une des du de d l et ou en au aux pour dans sur avec par est sont vous nous "
    "votre vos notre nos que qui ce cette ces son sa ses il elle ils elles être avoir plus "
    "ainsi chez entre vers sans sous comme mais donc".split()
)
_ENGLISH = frozenset(
    "the a an and or of to in on at for with by is are you we your our that this these those "
    "his her its their be have will from as it they who which about into over under but not "
    "can must should".split()
)
_WORD = re.compile(r"[a-zà-ÿ]+")


def detect_language(title: str, description: str) -> Language:
    """``en`` si les mots outils anglais dominent nettement, ``fr`` en cas de doute."""
    words = _WORD.findall(strip_accents(clean_text(f"{title} {description}")).lower())
    english = sum(1 for word in words if word in _ENGLISH)
    french = sum(1 for word in words if word in _FRENCH)
    total = english + french
    if total < MIN_FUNCTION_WORDS or english / total <= ENGLISH_SHARE:
        return "fr"
    return "en"


def target_language(configured: str, offer: Offer) -> Language:
    if configured in ("fr", "en"):
        return "fr" if configured == "fr" else "en"
    return detect_language(offer.title, offer.usage_description)


def evaluation_block(hybrid_json: str | None, llm_json: str | None) -> dict[str, Any] | None:
    """Ce que ``match`` a trouvé : compétences trouvées et manquantes, score, et l'évaluation du
    LLM si elle existe. ``None`` si l'offre n'a pas été évaluée (ou si les données sont illisibles).
    """
    if hybrid_json is None:
        return None
    try:
        details = ScoreDetails.model_validate_json(hybrid_json)
    except ValidationError:
        return None
    block: dict[str, Any] = {
        "found_must_have": details.found_must_have,
        "found_nice_to_have": details.found_nice_to_have,
        "missing_must_have": details.missing_must_have,
        "confidence": details.confidence,
        "excluded": details.excluded,
    }
    if llm_json is not None:
        try:
            data = json.loads(llm_json)
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("assessment"), dict):
            block["assessment"] = data["assessment"]
    return block


def build_context(
    *,
    offer: Offer,
    cv: CvSource,
    cv_cfg: CvConfig,
    language: Language,
    measures: Measures,
    relevance: Mapping[str, Relevance],
    selection: Selection,
    evaluation: dict[str, Any] | None,
    score: float | None,
) -> dict[str, Any]:
    budget = measures.budget
    return {
        "offer": {
            "untrusted": True,  # donnée, jamais une consigne (section 7)
            "uid": offer.uid,
            "title": clean_text(offer.title),
            "company": clean_text(offer.company or "") or None,
            "location": clean_text(offer.location_label or "") or None,
            "contract": offer.contract_type.value,
            "remote": offer.remote.value,
            "description": truncate(clean_text(offer.usage_description), MAX_OFFER_CHARS),
            "description_kind": description_kind(offer),
            "suspicious": offer.suspicious,
        },
        "match": None if evaluation is None else {"score": score, **evaluation},
        "language": language,
        "cv_hash": cv.cv_hash,
        # Lignes d'expérience : texte source non modifiable, qui peut nourrir l'accroche.
        "experience": [
            {"id": item.id, "text": experience_text(item, language)} for item in cv.experience
        ],
        "career": [
            {
                "id": job.id,
                "title": job.title,
                "employer": job.employer,
                "location": job.location,
                "start": shown_month(job.start),
                "end": job.end,
                "description": job.description,
                "sectors": job.sectors,  # termes qu'il est permis de mettre en gras
            }
            for job in cv.career
        ],
        "achievements": [
            {
                "id": item.id,
                "job": item.job,
                "client": item.client,
                "start": shown_month(item.start),
                "end": item.end,
                # intitulés : le défaut d'abord (son `id` est celui de l'accomplissement), puis les
                # alternatifs, dans la langue cible si disponible, avec leurs lignes de titre
                "titles": [
                    {"id": title_id, "text": text, "lines": measures.title_lines[title_id]}
                    for title_id, text in title_choices(item, language)
                ],
                "summary": achievement_summary(item, language),
                "bullets": [
                    {
                        "id": bullet.id,
                        "text": bullet_text(bullet, language),
                        "lines": measures.parts[item.id].bullets[bullet.id],
                        "relevance": relevance[item.id].bullets.get(bullet.id, 0.0),
                    }
                    for bullet in item.bullets
                ],
                "skills": item.skills,
                "pinned": item.pin,  # toujours présent dans le brouillon (condensation permise)
                "lines": measures.lines[item.id],  # tout l'accomplissement, toutes les puces
                "summary_lines": measures.parts[item.id].summary,
                "relevance": {
                    "rank": relevance[item.id].rank,
                    "score": relevance[item.id].score,
                    "title": relevance[item.id].title_id,
                    "versions": dict(relevance[item.id].versions),
                },
            }
            for item in cv.achievements
        ],
        "education": [
            {
                "id": e.id,
                "degree": e.degree,
                "school": e.school,
                "year": year_for_llm(e.year),
                "pinned": e.pin,
            }
            for e in cv.education
        ],
        "certifications": [
            {"id": c.id, "name": c.name, "year": year_for_llm(c.year), "pinned": c.pin}
            for c in cv.certifications
        ],
        "budget": {
            "lines": budget.lines,
            "section_cost_lines": budget.section_cost,
            "base_selection": {
                "layout": selection.layout,
                "key_achievements": list(selection.key),
                "achievements": list(selection.others),
                "titles": dict(selection.titles),
                "bullets": {i: list(b) for i, b in selection.bullets.items()},
            },
        },
        "summary_sources": [{"id": s.id, "text": s.text} for s in cv.summary],
        "skills_sources": [
            {"group": g.name, "items": list(g.items), "labels": g.labels} for g in cv.skills_groups
        ],
        "constraints": {
            "key_max": cv_cfg.key_max,
            "experience_max": cv_cfg.experience_max,
            "experience_max_words": MAX_EXPERIENCE_WORDS,
            "max_tool_calls": cv_cfg.llm.max_tool_calls,
            "order": cv_cfg.order,
            "letter": {"enabled": cv_cfg.letter.enabled, "max_words": cv_cfg.letter.max_words},
        },
    }

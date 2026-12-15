"""Préparation des textes à plonger dans l'espace des embeddings (section 4 de la spec ``match``).

Le texte d'une offre est une entrée non fiable : il est seulement nettoyé et tronqué ici, jamais
interprété.
"""

import hashlib
from dataclasses import dataclass
from typing import Literal

from vigie.career.versions import all_mission_versions
from vigie.match.embedders.base import Embedder
from vigie.match.profile import Profile
from vigie.radar.models import Offer
from vigie.radar.normalize import normalize_spaces, strip_invisible

# Chaque fournisseur déclare la limite de son modèle en jetons (``Embedder.max_tokens``, section 4
# de la spec) ; le texte est tronqué en caractères, à raison de 4 caractères par jeton (estimation
# usuelle, décision à confirmer : voir l'issue à-vérifier).
CHARS_PER_TOKEN = 4

# Une description plus courte rend le score peu fiable (section 4 : confiance « faible »).
LOW_CONFIDENCE_CHARS = 300

Confidence = Literal["faible", "normale"]


def clean_text(text: str) -> str:
    """Sans caractères invisibles, bidirectionnels ni de contrôle ; espaces normalisés."""
    return normalize_spaces(strip_invisible(text))


def truncate(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        raise ValueError("max_chars doit être strictement positif")
    return text[:max_chars].rstrip()


def max_chars_for(embedder: Embedder) -> int:
    """Longueur maximale en caractères d'un texte pour ce fournisseur (limite déclarée)."""
    return embedder.max_tokens * CHARS_PER_TOKEN


def text_hash(text: str) -> str:
    """Empreinte du texte exact envoyé au modèle : sert de clé de cache."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def offer_text(offer: Offer, max_chars: int) -> str:
    """``titre + entreprise + description``, nettoyé puis tronqué."""
    parts = [offer.title, offer.company or "", offer.usage_description]
    text = clean_text(" . ".join(part for part in (clean_text(p) for p in parts) if part))
    return truncate(text, max_chars)


def offer_confidence(offer: Offer) -> Confidence:
    """``faible`` si la description fait moins de 300 caractères (une fois nettoyée)."""
    length = len(clean_text(offer.usage_description))
    return "faible" if length < LOW_CONFIDENCE_CHARS else "normale"


def offer_owner(offer: Offer) -> str:
    return f"offer:{offer.uid}"


@dataclass(frozen=True)
class ProfileText:
    """Un texte du profil et son propriétaire pour le cache des embeddings."""

    owner: str
    text: str
    kind: Literal["summary", "mission", "role"]
    index: int  # rang d'un rôle (0 pour l'accroche et les missions)
    mission_id: str | None = None  # ``kind == "mission"`` : mission et version
    version_id: str | None = None


def profile_texts(profile: Profile, max_chars: int) -> list[ProfileText]:
    """Textes du profil : l'accroche, chaque version de chaque mission, un rôle par ligne.

    Les textes viennent de ``cv.yaml`` (accroche, missions) et de ``profile.yaml`` (rôles). Le
    propriétaire contient l'empreinte du profil (``profile.yaml`` et ``cv.yaml``) : un changement
    de l'un ou de l'autre donne d'autres propriétaires, donc invalide les embeddings du profil sans
    toucher à ceux des offres.
    """
    prefix = f"profile:{profile.profile_hash}"
    out: list[ProfileText] = []
    summary = " ".join(item.text for item in profile.career.summary)
    if clean_text(summary):
        out.append(
            ProfileText(f"{prefix}:summary", truncate(clean_text(summary), max_chars), "summary", 0)
        )
    for version in all_mission_versions(profile.career):
        out.append(
            ProfileText(
                f"{prefix}:version:{version.version_id}",
                truncate(clean_text(version.text), max_chars),
                "mission",
                0,
                version.mission_id,
                version.version_id,
            )
        )
    for rank, role in enumerate(profile.target_roles):
        out.append(
            ProfileText(
                f"{prefix}:role:{rank}", truncate(clean_text(role), max_chars), "role", rank
            )
        )
    return out

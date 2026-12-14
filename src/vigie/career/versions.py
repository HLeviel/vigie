"""Versions de texte d'une mission, pour la comparaison avec une offre (spec ``match`` 1.6).

Une mission a autant de versions que d'intitulés : celui par défaut (son ``id`` est celui de la
mission) et les intitulés alternatifs. Chaque version est un intitulé, le résumé et les puces, en
français. Les intitulés ne sont jamais concaténés : un vecteur qui mélange plusieurs métiers
ressemblerait un peu à chaque offre et beaucoup à aucune.
"""

from dataclasses import dataclass

from vigie.career.source import Achievement, CvSource


@dataclass(frozen=True)
class MissionVersion:
    mission_id: str
    version_id: str  # ``mission_id`` pour l'intitulé par défaut, sinon l'``id`` de l'alternatif
    title: str
    text: str  # intitulé + résumé + puces


def mission_body(item: Achievement) -> str:
    """Résumé et puces (français), sans intitulé."""
    return " . ".join([item.summary, *(bullet.text for bullet in item.bullets)])


def mission_versions(item: Achievement) -> list[MissionVersion]:
    """Versions d'une mission, l'intitulé par défaut d'abord."""
    body = mission_body(item)
    titles = [(item.id, item.title), *((alt.id, alt.text) for alt in item.alt_titles)]
    return [
        MissionVersion(item.id, version_id, title, f"{title} . {body}")
        for version_id, title in titles
    ]


def all_mission_versions(cv: CvSource) -> list[MissionVersion]:
    return [version for item in cv.achievements for version in mission_versions(item)]

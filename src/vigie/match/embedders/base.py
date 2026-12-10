"""Interface commune des fournisseurs d'embeddings (section 5 de la spec ``match``)."""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from vigie.errors import SafeMessageError

Kind = Literal["query", "document"]


@dataclass
class EmbedUsage:
    """Jetons d'entrée facturés par un fournisseur d'embeddings (compteurs seulement)."""

    calls: int = 0
    texts: int = 0
    prompt_tokens: int = 0


class EmbedderError(SafeMessageError):
    """Échec d'un fournisseur. Le message est fixe : il ne contient aucun texte d'offre ni de
    profil, aucun secret, aucun texte renvoyé par le fournisseur."""


class Embedder(Protocol):
    name: str  # ex. "local:<modèle>", "bedrock:<modèle>"
    dim: int
    max_tokens: int  # limite du modèle en jetons : les textes sont tronqués en conséquence

    def embed(self, texts: list[str], kind: Kind) -> list[list[float]]: ...


EmbedderFactory = Callable[..., Embedder]

# provider -> fabrique(modèle). Les fournisseurs s'inscrivent dans ``embedders/__init__.py``.
REGISTRY: dict[str, EmbedderFactory] = {}


def build_embedder(provider: str, model: str, **options: Any) -> Embedder:
    """Embedder du fournisseur ; ``options`` : ``region`` et ``dimensions`` (bedrock)."""
    import vigie.match.embedders  # noqa: F401  (inscrit les fournisseurs)

    try:
        factory = REGISTRY[provider]
    except KeyError:
        raise EmbedderError(f"fournisseur d'embeddings indisponible : {provider}") from None
    return factory(model, **options)


def normalize_vector(vector: Sequence[float]) -> list[float]:
    """Vecteur de norme 1. Refuse un vecteur nul ou non fini."""
    if not vector or not all(math.isfinite(x) for x in vector):
        raise EmbedderError("vecteur d'embedding invalide")
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0:
        raise EmbedderError("vecteur d'embedding nul")
    return [x / norm for x in vector]

"""Fournisseur ``openrouter`` : embeddings par ``POST /api/v1/embeddings`` (une clé, tous modèles).

Le modèle (``fournisseur/modèle``) et la dimension viennent de la configuration, jamais du code.
Chaque requête exclut les fournisseurs qui conservent les données (``provider.data_collection``
à ``"deny"``). ``provider.require_parameters`` n'est **pas** envoyé : la fiche de certains modèles
d'embeddings n'annonce aucun paramètre pris en charge, et l'exiger exclurait tous les fournisseurs.

Aucune clé, aucun texte d'offre ni de profil, aucun message du serveur dans les exceptions.
"""

import logging
from typing import Any

from pydantic import SecretStr

from vigie.llm.openrouter import (
    EMBEDDINGS_URL,
    OpenRouterClient,
    RequestFailed,
    UnexpectedResponse,
    UnreadableResponse,
    count_tokens,
    failure_message,
)
from vigie.match.embedders.base import EmbedderError, EmbedUsage, Kind
from vigie.radar.http import SourceHttpClient
from vigie.settings import Settings

logger = logging.getLogger(__name__)

URL = EMBEDDINGS_URL
# Textes par requête : 96 par défaut (spec), la documentation d'OpenRouter ne donne pas de limite
# différente ; l'appelant (le cache des embeddings) en envoie 64 à la fois.
MAX_TEXTS = 96
# Limite de contexte déclarée pour ce fournisseur : 8 000 jetons (valeur donnée par le
# propriétaire pour Cohere Embed 5 Pro ; source non vérifiée, issue à-vérifier). Elle s'applique à
# tout modèle choisi par la configuration.
MAX_TOKENS = 8_000
# Paramètres envoyés, nommés dans le message si le modèle ne les accepte pas.
SENT_PARAMETERS = ("dimensions", "input_type", "provider.data_collection=deny")


class OpenRouterEmbedder:
    def __init__(
        self,
        model: str,
        api_key: SecretStr,
        *,
        dimensions: int,
        client: SourceHttpClient | None = None,
    ) -> None:
        if dimensions <= 0:
            raise EmbedderError("dimensions doit être strictement positif")
        self._model = model
        self.dim = dimensions
        self.max_tokens = MAX_TOKENS
        self.name = f"openrouter:{model}@{dimensions}"
        self._api = OpenRouterClient(api_key, client)
        self.usage = EmbedUsage()  # cumul de ce fournisseur
        self.last_usage = EmbedUsage()  # dernier appel à ``embed`` (tous ses lots)

    def embed(self, texts: list[str], kind: Kind) -> list[list[float]]:
        self.last_usage = EmbedUsage()
        vectors: list[list[float]] = []
        for start in range(0, len(texts), MAX_TEXTS):
            vectors.extend(self._embed_batch(texts[start : start + MAX_TEXTS], kind))
        return vectors

    def _embed_batch(self, texts: list[str], kind: Kind) -> list[list[float]]:
        body = {
            "model": self._model,
            "input": texts,
            "dimensions": self.dim,
            "encoding_format": "float",
            "input_type": "search_query" if kind == "query" else "search_document",
            "provider": {"data_collection": "deny"},
        }
        try:
            payload = self._api.post(URL, body)
        except RequestFailed as exc:
            raise _failure(exc.status) from None
        except UnreadableResponse:
            raise EmbedderError("réponse OpenRouter illisible (JSON attendu)") from None
        except UnexpectedResponse:
            raise EmbedderError("réponse OpenRouter inattendue (embeddings)") from None
        vectors = self._parse(payload, len(texts))
        self._record_usage(payload, len(texts))
        return vectors

    def _record_usage(self, payload: Any, texts: int) -> None:
        """Jetons d'entrée renvoyés par l'API ; une valeur absente ou invalide compte 0."""
        usage = payload.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        tokens = usage.get("prompt_tokens", usage.get("total_tokens"))
        used = count_tokens(tokens)
        for total in (self.usage, self.last_usage):
            total.calls += 1
            total.texts += texts
            total.prompt_tokens += used

    def _parse(self, payload: Any, expected: int) -> list[list[float]]:
        """``data[]`` de ``{index, embedding}`` : un vecteur par texte, rangé par ``index``, de la
        dimension configurée. Tout autre forme (base64, doublons, trou) est refusée."""
        try:
            items = payload["data"]
            if not isinstance(items, list) or len(items) != expected:
                raise ValueError
            by_index: dict[int, list[float]] = {}
            for item in items:
                index, embedding = item["index"], item["embedding"]
                if (
                    not isinstance(index, int)
                    or isinstance(index, bool)
                    or not 0 <= index < expected
                    or index in by_index
                    or not isinstance(embedding, list)
                ):
                    raise ValueError
                by_index[index] = [float(x) for x in embedding]
        except (KeyError, TypeError, ValueError):
            raise EmbedderError("réponse OpenRouter inattendue (embeddings)") from None
        # `expected` éléments, indices distincts dans [0, expected) : il n'y a ni trou ni doublon
        vectors = [by_index[i] for i in range(expected)]
        if any(len(vector) != self.dim for vector in vectors):
            raise EmbedderError("dimension de vecteur OpenRouter inattendue")
        return vectors


def _failure(status: int | None) -> EmbedderError:
    """Message fixe selon le code HTTP : jamais le corps de la réponse ni un texte envoyé."""
    return EmbedderError(
        failure_message(
            status,
            other=(
                "OpenRouter n'a pas pu traiter la requête d'embeddings (HTTP {status}) : le "
                "modèle n'existe pas pour les embeddings ou n'accepte pas les paramètres envoyés "
                f"({', '.join(SENT_PARAMETERS)})"
            ),
        )
    )


def create(model: str, **options: Any) -> OpenRouterEmbedder:
    """Fabrique du registre : la clé vient de ``settings.py`` (seul lecteur de l'environnement)."""
    dimensions = options.get("dimensions")
    if not isinstance(dimensions, int):
        raise EmbedderError("match.embeddings.dimensions est obligatoire avec openrouter")
    key = Settings().openrouter_api_key
    if key is None:
        raise EmbedderError("variable d'environnement manquante : OPENROUTER_API_KEY")
    return OpenRouterEmbedder(model, key, dimensions=dimensions)

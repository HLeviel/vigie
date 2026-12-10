"""Fournisseur ``bedrock`` : embeddings AWS Bedrock, authentification par OIDC (aucun secret).

Une seule famille est prise en charge : **Cohere Embed v4** (section 5 de la spec ``match``).
L'identifiant vient toujours de ``match.embeddings.model`` ; le code reconnaît la famille à
``cohere.embed-v4`` (avec ou sans ``:0``), avec ou sans préfixe de profil d'inférence (``us.``,
``eu.``, ``global.``). Tout autre modèle est refusé : leur format n'est pas vérifié.

Requête (``InvokeModel``) : ``texts``, ``input_type`` (``search_query`` si ``kind`` vaut ``query``,
``search_document`` sinon), ``embedding_types: ["float"]``, ``output_dimension``. Réponse : les
deux formes documentées (``embeddings: [[…]]`` ou ``embeddings: {"float": [[…]]}``), le reste est
refusé ; le nombre de vecteurs et leur dimension sont vérifiés.

Aucun nom de modèle, texte ou message d'erreur AWS dans les exceptions : le code d'erreur AWS
(``AccessDeniedException``…) seulement.
"""

import json
import re
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from vigie.match.config import BEDROCK_DIMENSIONS, DEFAULT_BEDROCK_DIMENSION
from vigie.match.embedders.base import EmbedderError, Kind

# `cohere.embed-v4`, `cohere.embed-v4:0`, `us.cohere.embed-v4:0`, `eu.…`, `global.…`
_MODEL_ID = re.compile(r"^(?:(?:us|eu|global)\.)?cohere\.embed-v4(?::\d+)?$")
ACCEPTED_FORMS = (
    "cohere.embed-v4 ou cohere.embed-v4:0, avec ou sans préfixe de profil d'inférence "
    "(us., eu., global.)"
)
# Textes par appel : limite de Cohere, à confirmer sur Bedrock (en cas d'écart, s'arrêter et
# demander). L'appelant en envoie 64 à la fois.
MAX_TEXTS = 96
# Contexte de Cohere Embed v4 (spec match, section 5) : 128 000 jetons.
MAX_TOKENS = 128_000


def is_supported_model(model: str) -> bool:
    return _MODEL_ID.match(model) is not None


class BedrockEmbedder:
    def __init__(
        self,
        model: str,
        client: Any | None = None,
        *,
        region: str | None = None,
        dimensions: int | None = None,
    ) -> None:
        if not is_supported_model(model):
            raise EmbedderError(
                f"modèle Bedrock non pris en charge : seul Cohere Embed v4 l'est ({ACCEPTED_FORMS})"
            )
        dim = dimensions if dimensions is not None else DEFAULT_BEDROCK_DIMENSION
        if dim not in BEDROCK_DIMENSIONS:
            raise EmbedderError(
                "dimension Bedrock non prise en charge : "
                + ", ".join(str(d) for d in BEDROCK_DIMENSIONS)
            )
        self._model = model
        self._region = region
        self.dim = dim
        self.max_tokens = MAX_TOKENS
        # Changer de modèle ou de dimension change le nom : tout est réencodé (cache par nom).
        self.name = f"bedrock:{model}@{dim}"
        self._client = client

    def _runtime(self) -> Any:
        if self._client is None:
            try:
                import boto3  # import tardif : inutile hors des exécutions avec Bedrock
                from botocore.config import Config

                self._client = boto3.client(
                    "bedrock-runtime",
                    region_name=self._region,  # None : région de la session AWS
                    config=Config(
                        retries={"max_attempts": 3, "mode": "standard"},
                        connect_timeout=10,
                        read_timeout=30,
                    ),
                )
            except BotoCoreError:
                raise EmbedderError("client Bedrock impossible à créer (région ?)") from None
        return self._client

    def embed(self, texts: list[str], kind: Kind) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), MAX_TEXTS):
            vectors.extend(self._embed_batch(texts[start : start + MAX_TEXTS], kind))
        return vectors

    def _embed_batch(self, texts: list[str], kind: Kind) -> list[list[float]]:
        # ``truncate`` et ``max_tokens`` ne sont pas envoyés : les textes sont tronqués avant
        # l'appel à la limite déclarée par ce fournisseur (``MAX_TOKENS``).
        body = {
            "texts": texts,
            "input_type": "search_query" if kind == "query" else "search_document",
            "embedding_types": ["float"],
            "output_dimension": self.dim,
        }
        payload = self._invoke(body)
        try:
            embeddings = payload["embeddings"]
            if isinstance(embeddings, dict):  # forme « par type » : {"float": [[...], ...]}
                embeddings = embeddings["float"]
            if not isinstance(embeddings, list) or len(embeddings) != len(texts):
                raise ValueError
            vectors = [[float(x) for x in vector] for vector in embeddings]
        except (KeyError, TypeError, ValueError):
            raise EmbedderError("réponse Bedrock inattendue") from None
        if any(len(vector) != self.dim for vector in vectors):
            raise EmbedderError("dimension de vecteur Bedrock inattendue")
        return vectors

    def _invoke(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._runtime().invoke_model(
                modelId=self._model,
                body=json.dumps(body),
                contentType="application/json",
                accept="application/json",
            )
            payload = json.loads(response["body"].read())
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", "inconnu"))
            raise EmbedderError(f"appel Bedrock refusé ou en échec ({code})") from None
        except BotoCoreError:
            raise EmbedderError("appel Bedrock impossible (réseau ou configuration)") from None
        except (KeyError, TypeError, ValueError):
            raise EmbedderError("réponse Bedrock inattendue") from None

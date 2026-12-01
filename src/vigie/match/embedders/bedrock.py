"""Fournisseur ``bedrock`` : embeddings AWS Bedrock, authentification par OIDC (aucun secret).

Un seul modèle est pris en charge : **Cohere Embed v4** (identifiant commençant par
``cohere.embed-v4``), en 1024 dimensions. Format de requête et de réponse d'après la documentation
AWS : ``texts`` (96 au plus), ``input_type`` (``search_query`` ou ``search_document``),
``embedding_types: ["float"]``, ``output_dimension``. Les autres modèles ont d'autres formats, non
vérifiés : ils sont refusés plutôt que devinés.

Aucun nom de modèle, texte ou message d'erreur AWS dans les exceptions : le code d'erreur AWS
(``AccessDeniedException``…) seulement.
"""

import json
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from vigie.match.embedders.base import EmbedderError, Kind

COHERE_V4_PREFIX = "cohere.embed-v4"  # la doc AWS écrit `cohere.embed-v4` et `cohere.embed-v4:0`
# Dimension demandée explicitement (valeurs documentées : 256, 512, 1024, 1536 ; défaut 1536) :
# 1024 par choix, la longueur de chaque réponse est contrôlée.
DIMENSIONS = 1024
MAX_TEXTS = 96  # textes par appel (« Max 96 per call ») ; l'appelant en envoie 64


class BedrockEmbedder:
    def __init__(self, model: str, client: Any | None = None) -> None:
        if not model.startswith(COHERE_V4_PREFIX):
            raise EmbedderError(
                f"modèle Bedrock non pris en charge : seul Cohere Embed v4 ({COHERE_V4_PREFIX}…) "
                "l'est"
            )
        self._model = model
        self.name = f"bedrock:{model}"
        self.dim = DIMENSIONS
        self._client = client

    def _runtime(self) -> Any:
        if self._client is None:
            try:
                import boto3  # import tardif : inutile hors des exécutions avec Bedrock
                from botocore.config import Config

                self._client = boto3.client(
                    "bedrock-runtime",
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
        # ``truncate`` et ``max_tokens`` ne sont pas envoyés : nos textes (2 000 caractères au plus)
        # sont très en dessous de la limite de contexte documentée.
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
            return [[float(x) for x in vector] for vector in embeddings]
        except (KeyError, TypeError, ValueError):
            raise EmbedderError("réponse Bedrock inattendue") from None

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

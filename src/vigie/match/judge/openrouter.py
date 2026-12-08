"""Juge OpenRouter : ``POST /api/v1/chat/completions`` (format compatible OpenAI).

Un seul fournisseur pour changer de modèle par simple configuration. Chaque requête exige un
fournisseur qui respecte le schéma (``provider.require_parameters``) et exclut ceux qui conservent
les données (``provider.data_collection: "deny"``). Aucun secret, aucune offre ni aucune réponse
du serveur dans les messages d'erreur ; la clé n'est jamais journalisée.
"""

import json
import logging
from typing import Any

from pydantic import SecretStr, ValidationError

from vigie.llm.openrouter import (
    CHAT_URL,
    REQUIRED_CHAT_PARAMETERS,
    OpenRouterClient,
    RequestFailed,
    UnexpectedResponse,
    UnreadableResponse,
    chat_body,
    chat_reply,
    chat_usage,
    failure_message,
)
from vigie.match.config import LlmConfig
from vigie.match.judge.base import (
    Assessment,
    JudgeInvalidResponse,
    JudgeTruncatedResponse,
    JudgeUnavailable,
    OfferView,
    Usage,
    assessment_schema,
)
from vigie.match.judge.prompt import messages
from vigie.match.profile import Profile
from vigie.radar.http import SourceHttpClient
from vigie.settings import Settings

logger = logging.getLogger(__name__)

URL = CHAT_URL
SCHEMA_NAME = "assessment"
# Paramètres exigés à chaque requête : nommés dans le message si le modèle ne les permet pas.
REQUIRED_PARAMETERS = REQUIRED_CHAT_PARAMETERS


class OpenRouterJudge:
    def __init__(
        self,
        model: str,
        api_key: SecretStr,
        *,
        temperature: float = 0.0,
        max_tokens: int = 800,
        client: SourceHttpClient | None = None,
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._api = OpenRouterClient(api_key, client)
        self.name = f"openrouter:{model}"
        self.usage = Usage()
        self.last_usage = Usage()

    def _body(self, profile: Profile, offer: OfferView) -> dict[str, Any]:
        return chat_body(
            self._model,
            messages(profile, offer),
            schema_name=SCHEMA_NAME,
            schema=assessment_schema(),
            temperature=self._temperature,
            max_tokens=self._max_tokens,
        )

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._api.post(URL, body)
        except RequestFailed as exc:
            raise _unavailable(exc.status) from None
        except UnreadableResponse:
            raise JudgeInvalidResponse("réponse OpenRouter illisible (JSON attendu)") from None
        except UnexpectedResponse as exc:
            raise JudgeInvalidResponse(str(exc)) from None

    def _record_usage(self, payload: dict[str, Any]) -> None:
        self.last_usage = chat_usage(payload)
        self.usage.calls += 1
        self.usage.prompt_tokens += self.last_usage.prompt_tokens
        self.usage.completion_tokens += self.last_usage.completion_tokens

    def assess(self, profile: Profile, offer: OfferView) -> Assessment:
        self.last_usage = Usage()
        payload = self._post(self._body(profile, offer))
        self._record_usage(payload)
        try:
            reply = chat_reply(payload)
        except UnexpectedResponse as exc:
            raise JudgeInvalidResponse(str(exc)) from None
        if reply.truncated:
            # Modèle de raisonnement ou réponse trop longue : un nouvel essai n'y changerait rien.
            raise JudgeTruncatedResponse("réponse tronquée : augmenter match.llm.max_tokens")
        content = reply.content
        if not isinstance(content, str) or not content.strip():
            raise JudgeInvalidResponse("réponse OpenRouter vide")
        try:
            return Assessment.model_validate(json.loads(content))
        except (ValueError, ValidationError):
            raise JudgeInvalidResponse("réponse non conforme au schéma") from None


def _unavailable(status: int | None) -> JudgeUnavailable:
    """Message fixe selon le code HTTP : jamais le corps de la réponse, jamais l'offre."""
    return JudgeUnavailable(
        failure_message(
            status,
            other=(
                "OpenRouter n'a pas pu traiter la requête (HTTP {status}) : le modèle ne permet "
                f"peut-être pas les paramètres exigés ({', '.join(REQUIRED_PARAMETERS)}) ; "
                "choisir un autre modèle"
            ),
        )
    )


def create(config: LlmConfig, settings: Settings) -> OpenRouterJudge:
    if config.model is None:
        raise JudgeUnavailable("match.llm.model est obligatoire")
    if settings.openrouter_api_key is None:
        raise JudgeUnavailable("variable d'environnement manquante : OPENROUTER_API_KEY")
    return OpenRouterJudge(
        config.model,
        settings.openrouter_api_key,
        temperature=config.temperature,
        max_tokens=config.max_tokens,
    )

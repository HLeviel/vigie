"""Client de l'API Decisions d'OpenRouter (modèles de décision, par exemple Jev de TypeSafe).

Section 5 de la spec ``cv``. ``POST https://openrouter.ai/api/alpha/decisions`` ; corps ``model``,
``state`` (objet de champs texte), ``questions`` (objet nommé) et ``provider``. L'API est en
**alpha** : sa forme peut changer. Le client commun (``OpenRouterClient``) fournit la clé masquée,
les nouvelles tentatives et les messages d'erreur fixes.

Formes vérifiées par un appel réel le 14/12/2026 (données fictives) :
``{model, answers: {<question>: {type, noul}}, usage: {input_tokens, output_tokens, cost, …}, id,
provider}``. Pour ``noul``, la réponse est la probabilité du oui, sans ``confidence`` (facultative
partout). Lu dans la documentation (non vérifié par appel) : ``score`` renvoie une espérance sur
``0…N-1`` (``N`` niveaux) et ``refusal`` signale un refus du fournisseur.

**Non répondu** : une question absente de ``answers``, une réponse ``refusal``, un type inattendu ou
une valeur hors de 0 à 1 n'est jamais interprété comme un verdict : la valeur est ``None``.

Aucune clé, aucun texte envoyé ni aucune réponse du serveur dans les messages d'erreur.
"""

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import SecretStr

from vigie.errors import SafeMessageError
from vigie.llm.openrouter import (
    DECISIONS_URL,
    OpenRouterClient,
    RequestFailed,
    UnexpectedResponse,
    UnreadableResponse,
    count_tokens,
    failure_message,
)
from vigie.radar.http import SourceHttpClient

logger = logging.getLogger(__name__)

# Option interne facile à retirer : la requête avec ``provider.data_collection: "deny"`` est
# acceptée par l'API (appel réel du 14/12/2026) ; son respect n'est pas démontrable de l'extérieur.
SEND_DATA_COLLECTION_DENY = True

QuestionType = Literal["noul", "score"]


class DecisionsError(SafeMessageError):
    """Appel à l'API Decisions en échec. Le message est fixe."""


@dataclass(frozen=True)
class Answer:
    """Réponse à une question : ``value`` est une pertinence de 0 à 1, ``None`` si non répondue."""

    value: float | None
    confidence: float | None = None


@dataclass
class DecisionUsage:
    """Cumul d'un client : compteurs seulement."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float | None = None  # crédits renvoyés par l'API (``usage.cost``) ; ``None`` si jamais

    def add(self, other: "DecisionUsage") -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        if other.cost is not None:
            self.cost = (self.cost or 0.0) + other.cost


@dataclass(frozen=True)
class Decision:
    model: str  # version datée renvoyée par l'API (``typesafe/jev-1.14-20261014``)
    answers: dict[str, Answer] = field(default_factory=dict)
    usage: DecisionUsage = field(default_factory=DecisionUsage)


def noul_question(instructions: str, yes: str, no: str) -> dict[str, Any]:
    """Question oui ou non ; ``criteria`` décrit le oui (``true``) et le non (``false``)."""
    return {"type": "noul", "instructions": instructions, "criteria": {"true": yes, "false": no}}


def score_question(instructions: str, levels: list[str]) -> dict[str, Any]:
    """Question à niveaux ordonnés, du plus faible au plus fort (au moins deux)."""
    if len(levels) < 2:
        raise ValueError("une question score exige au moins deux niveaux")
    return {"type": "score", "instructions": instructions, "criteria": list(levels)}


def decisions_body(
    model: str, state: dict[str, str], questions: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    body: dict[str, Any] = {"model": model, "state": state, "questions": questions}
    if SEND_DATA_COLLECTION_DENY:
        body["provider"] = {"data_collection": "deny"}
    return body


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _answer(question: dict[str, Any], raw: object) -> Answer:
    """Pertinence de 0 à 1 d'une réponse, ``Answer(None)`` si elle ne peut pas être lue."""
    if not isinstance(raw, dict) or raw.get("type") != question["type"]:
        return Answer(None)  # refusal, type inattendu
    confidence = _number(raw.get("confidence"))
    if question["type"] == "noul":
        value = _number(raw.get("noul"))
    else:
        position = _number(raw.get("score"))
        levels = len(question["criteria"])
        value = None if position is None else position / (levels - 1)
    if value is None or not 0.0 <= value <= 1.0:
        return Answer(None)
    return Answer(value, confidence)


def _usage(payload: dict[str, Any]) -> DecisionUsage:
    raw = payload.get("usage")
    raw = raw if isinstance(raw, dict) else {}
    cost = _number(raw.get("cost"))
    return DecisionUsage(
        calls=1,
        input_tokens=count_tokens(raw.get("input_tokens")),
        output_tokens=count_tokens(raw.get("output_tokens")),
        cost=cost if cost is not None and cost >= 0 else None,
    )


class DecisionsClient:
    def __init__(self, api_key: SecretStr, client: SourceHttpClient | None = None) -> None:
        self._api = OpenRouterClient(api_key, client)
        self.usage = DecisionUsage()  # cumul de ce client

    def decide(
        self, model: str, state: dict[str, str], questions: dict[str, dict[str, Any]]
    ) -> Decision:
        """Un appel : une réponse par question (``Answer(None)`` si non répondue)."""
        try:
            payload = self._api.post(DECISIONS_URL, decisions_body(model, state, questions))
        except RequestFailed as exc:
            raise DecisionsError(_failure(exc.status)) from None
        except UnreadableResponse:
            raise DecisionsError("réponse Decisions illisible (JSON attendu)") from None
        except UnexpectedResponse:
            raise DecisionsError("réponse Decisions inattendue") from None
        answers = payload.get("answers")
        returned = payload.get("model")
        if not isinstance(answers, dict) or not isinstance(returned, str) or not returned:
            raise DecisionsError("réponse Decisions inattendue (answers ou model absent)")
        usage = _usage(payload)
        self.usage.add(usage)
        return Decision(
            returned,
            {name: _answer(question, answers.get(name)) for name, question in questions.items()},
            usage,
        )


def _failure(status: int | None) -> str:
    return failure_message(
        status,
        other=(
            "OpenRouter n'a pas pu traiter la requête Decisions (HTTP {status}) : API en alpha, "
            "modèle de décision inconnu ou paramètres refusés (model, state, questions, "
            "provider.data_collection=deny)"
        ),
    )

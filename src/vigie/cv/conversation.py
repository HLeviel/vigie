"""Échange avec le modèle de rédaction, commun à la rédaction du brouillon, de la lettre et à
l'import d'un CV : exceptions de la rédaction, neutralisation des chevrons des données, lecture du
JSON, accumulation des jetons et boucle « appel, validation, vérification, correction ».

Aucune clé, aucun texte d'offre ni de CV, aucune réponse du serveur dans les messages d'erreur.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from vigie.cv.verify import Rejection
from vigie.llm.openrouter import (
    CHAT_URL,
    REQUIRED_CHAT_PARAMETERS,
    OpenRouterClient,
    RequestFailed,
    UnexpectedResponse,
    UnreadableResponse,
    Usage,
    chat_body,
    chat_reply,
    chat_usage,
    failure_message,
)


class WriterError(Exception):
    """Échec de la rédaction. Le message est fixe : jamais un texte d'offre, de CV ou de réponse."""


class WriterUnavailable(WriterError):
    """Clé refusée, crédits, paramètre non géré par le modèle, réseau : inutile de réessayer."""


class WriterTruncated(WriterError):
    """Réponse coupée par ``max_tokens`` : un nouvel essai donnerait la même chose."""


class WriterNoDraft(WriterError):
    """Aucune réponse exploitable (JSON ou schéma invalide) après toutes les tentatives."""


def defang(text: str) -> str:
    """Remplace les chevrons : une donnée ne peut ni fermer ``</contexte>`` ni ouvrir une balise."""
    return text.replace("<", "‹").replace(">", "›")


INVALID_MESSAGE = (
    "Ta réponse n'est pas conforme au schéma demandé (JSON illisible, champ manquant, inconnu ou "
    "de type incorrect). Renvoie le brouillon complet, au format demandé."
)


@dataclass(frozen=True)
class ConversationOutcome[T]:
    value: T
    rejections: list[Rejection]
    first: int
    repairs: int
    invalid: int
    usage: Usage


def json_content(content: object) -> Any | None:
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        return json.loads(content)
    except ValueError:
        return None


def unavailable(status: int | None, parameters: Sequence[str]) -> WriterUnavailable:
    return WriterUnavailable(
        failure_message(
            status,
            other=(
                "OpenRouter n'a pas pu traiter la requête (HTTP {status}) : le modèle ne permet "
                f"peut-être pas les paramètres exigés ({', '.join(parameters)}) ; "
                "choisir un autre modèle dans cv.llm.model"
            ),
        )
    )


def converse[T](
    messages: list[dict[str, str]],
    *,
    api: OpenRouterClient,
    model: str,
    temperature: float,
    max_tokens: int,
    max_repairs: int,
    schema_name: str,
    schema: dict[str, Any],
    parse: Callable[[Any], T | None],
    check: Callable[[T], list[Rejection]],
    repair: Callable[[T, list[Rejection]], str],
) -> ConversationOutcome[T]:
    """Appel, validation, vérification, puis au plus ``max_repairs`` corrections."""
    usage = Usage()
    invalid = 0
    first: int | None = None
    last: tuple[T, list[Rejection]] | None = None
    for attempt in range(max_repairs + 1):
        body = chat_body(
            model,
            messages,
            schema_name=schema_name,
            schema=schema,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        try:
            payload = api.post(CHAT_URL, body)
            reply = chat_reply(payload)
        except RequestFailed as exc:
            raise unavailable(exc.status, REQUIRED_CHAT_PARAMETERS) from None
        except (UnreadableResponse, UnexpectedResponse):
            reply = None
            payload = {}
        call = chat_usage(payload)
        add_usage(usage, call)
        if reply is not None and reply.truncated:
            raise WriterTruncated("réponse tronquée : augmenter cv.llm.max_tokens")
        content = reply.content if reply and isinstance(reply.content, str) else ""
        try:
            value = parse(json_content(content))
        except ValidationError:
            value = None
        final_attempt = attempt == max_repairs
        if value is None:
            invalid += 1
            if final_attempt:
                break
            messages += [
                {"role": "assistant", "content": content or "{}"},
                {"role": "user", "content": INVALID_MESSAGE},
            ]
            continue
        rejections = check(value)
        last = (value, rejections)
        if first is None:
            first = len(rejections)
        if not rejections or final_attempt:
            break
        messages += [
            {"role": "assistant", "content": content},
            {"role": "user", "content": repair(value, rejections)},
        ]
    if last is None:
        raise WriterNoDraft(
            f"aucune réponse exploitable du modèle après {usage.calls} appel(s) : "
            "réponse hors schéma"
        )
    return ConversationOutcome(last[0], last[1], first or 0, usage.calls - 1, invalid, usage)


def add_usage(total: Usage, call: Usage) -> None:
    total.calls += call.calls
    total.prompt_tokens += call.prompt_tokens
    total.completion_tokens += call.completion_tokens
    if call.cost is not None:
        total.cost = (total.cost or 0.0) + call.cost

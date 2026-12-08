"""Rédaction du brouillon de CV par LLM (section 9 de la spec ``cv``) et boucle de correction.

Le LLM reçoit le contexte (``vigie cv context``) et rend un brouillon structuré (``LlmDraft``) ;
le code y ajoute ce qu'il impose (offre, ``cv_hash``, langue, ``gaps`` de ``match``). Le texte de
l'offre est une **donnée** : elle part dans un bloc délimité dont les chevrons sont neutralisés, et
le vérificateur déterministe reste la seconde barrière.

Si le vérificateur rejette des éléments ou si la page 2 déborde, un nouvel appel renvoie au LLM la
liste des rejets (contrôle et élément en cause, jamais le texte de l'offre ni une phrase), et en cas
de débordement les lignes mesurées de ses reformulations. Au plus ``max_repairs`` tentatives, puis
échec fermé (le rendu remplace ou retire ce qui reste rejeté).

Aucune clé, aucun texte d'offre ni de CV, aucune réponse du serveur dans les messages d'erreur.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

from pydantic import ValidationError

from vigie.cv.schema import Draft, LlmDraft, llm_draft_response_schema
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

# À changer avec le fichier du prompt : le rapport et ``cv_runs`` l'enregistrent.
PROMPT_VERSION = "cv_v1"
PROMPT_FILE = f"prompts/{PROMPT_VERSION}.md"
SCHEMA_NAME = "brouillon"
LAYOUT_CONTROL = "Mise en page"


class WriterError(Exception):
    """Échec de la rédaction. Le message est fixe : jamais un texte d'offre, de CV ou de réponse."""


class WriterUnavailable(WriterError):
    """Clé refusée, crédits, paramètre non géré par le modèle, réseau : inutile de réessayer."""


class WriterTruncated(WriterError):
    """Réponse coupée par ``max_tokens`` : un nouvel essai donnerait la même chose."""


class WriterNoDraft(WriterError):
    """Aucune réponse exploitable (JSON ou schéma invalide) après toutes les tentatives."""


def system_prompt() -> str:
    return resources.files("vigie.cv").joinpath(PROMPT_FILE).read_text(encoding="utf-8")


def _defang(text: str) -> str:
    """Remplace les chevrons : une donnée ne peut ni fermer ``</contexte>`` ni ouvrir une balise."""
    return text.replace("<", "‹").replace(">", "›")


def user_message(context: dict[str, Any]) -> str:
    data = _defang(json.dumps(context, ensure_ascii=False, indent=1))
    return f"<contexte>\n{data}\n</contexte>"


def initial_messages(context: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": user_message(context)},
    ]


def repair_message(rejections: Sequence[Rejection], lines: dict[str, int]) -> str:
    """Message de correction : contrôle et élément en cause pour chaque rejet, jamais une phrase.

    ``lines`` donne, en cas de débordement, les lignes mesurées des reformulations du brouillon.
    """
    out = ["Le vérificateur a rejeté ces éléments (chemin | contrôle | élément) :"]
    out += [f"- {r.path} | {r.control} | {r.element}" for r in rejections]
    if any(r.control == LAYOUT_CONTROL for r in rejections) and lines:
        measured = ", ".join(f"{source} : {count}" for source, count in sorted(lines.items()))
        out.append(f"Lignes mesurées de tes reformulations : {measured}.")
    out.append(
        "Renvoie le brouillon complet corrigé, au même format et avec les mêmes règles : "
        "retire ou recopie (`text: null`) ce qui est rejeté, et choisis moins d'accomplissements "
        "ou des reformulations plus courtes si la page 2 déborde."
    )
    return "\n".join(out)


INVALID_MESSAGE = (
    "Ta réponse n'est pas conforme au schéma demandé (JSON illisible, champ manquant, inconnu ou "
    "de type incorrect). Renvoie le brouillon complet, au format demandé."
)


@dataclass(frozen=True)
class WriterResult:
    draft: Draft
    rejections: list[Rejection]  # ceux du dernier brouillon (contenu et mise en page)
    first_rejections: int  # rejets du premier brouillon valide
    repairs: int  # appels de correction (hors premier appel)
    invalid_responses: int  # réponses hors schéma
    usage: Usage = field(default_factory=Usage)


Checker = Callable[[Draft], list[Rejection]]
Measurer = Callable[[Draft], dict[str, int]]


def _parse(content: object, base: Draft) -> Draft | None:
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        written = LlmDraft.model_validate(json.loads(content))
    except (ValueError, ValidationError):
        return None
    return written.to_draft(
        offer_uid=base.offer_uid, cv_hash=base.cv_hash, language=base.language, gaps=base.gaps
    )


def _unavailable(status: int | None) -> WriterUnavailable:
    return WriterUnavailable(
        failure_message(
            status,
            other=(
                "OpenRouter n'a pas pu traiter la requête (HTTP {status}) : le modèle ne permet "
                f"peut-être pas les paramètres exigés ({', '.join(REQUIRED_CHAT_PARAMETERS)}) ; "
                "choisir un autre modèle dans cv.llm.model"
            ),
        )
    )


def write_draft(
    context: dict[str, Any],
    base: Draft,
    *,
    api: OpenRouterClient,
    model: str,
    temperature: float,
    max_tokens: int,
    max_repairs: int,
    check: Checker,
    measure_reformulations: Measurer,
) -> WriterResult:
    """Brouillon rédigé par le LLM et corrigé au plus ``max_repairs`` fois.

    ``base`` est le brouillon de base (offre, ``cv_hash``, langue, ``gaps``). ``check`` rend les
    rejets du vérificateur et de la mise en page ; ``measure_reformulations`` les lignes mesurées
    des reformulations d'un brouillon. Lève ``WriterNoDraft`` si aucune réponse n'est exploitable.
    """
    schema = llm_draft_response_schema()
    messages = initial_messages(context)
    usage = Usage()
    invalid = 0
    first: int | None = None
    last: tuple[Draft, list[Rejection]] | None = None
    for attempt in range(max_repairs + 1):
        body = chat_body(
            model,
            messages,
            schema_name=SCHEMA_NAME,
            schema=schema,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        try:
            payload = api.post(CHAT_URL, body)
            reply = chat_reply(payload)
        except RequestFailed as exc:
            raise _unavailable(exc.status) from None
        except (UnreadableResponse, UnexpectedResponse):
            reply = None
            payload = {}
        call = chat_usage(payload)
        usage.calls += 1
        usage.prompt_tokens += call.prompt_tokens
        usage.completion_tokens += call.completion_tokens
        if reply is not None and reply.truncated:
            raise WriterTruncated("réponse tronquée : augmenter cv.llm.max_tokens")
        draft = _parse(reply.content if reply else None, base)
        final_attempt = attempt == max_repairs
        content = reply.content if reply and isinstance(reply.content, str) else ""
        if draft is None:
            invalid += 1
            if final_attempt:
                break
            messages += [
                {"role": "assistant", "content": content or "{}"},
                {"role": "user", "content": INVALID_MESSAGE},
            ]
            continue
        rejections = check(draft)
        last = (draft, rejections)
        if first is None:
            first = len(rejections)
        if not rejections or final_attempt:
            break
        messages += [
            {"role": "assistant", "content": content},
            {"role": "user", "content": repair_message(rejections, measure_reformulations(draft))},
        ]
    if last is None:
        raise WriterNoDraft(
            f"aucune réponse exploitable du modèle après {usage.calls} appel(s) : "
            "réponse hors schéma"
        )
    return WriterResult(
        draft=last[0],
        rejections=last[1],
        first_rejections=first or 0,
        repairs=usage.calls - 1,
        invalid_responses=invalid,
        usage=usage,
    )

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
from typing import Any, Literal

from pydantic import ValidationError

from vigie.cv.draft_render import LayoutFeedback
from vigie.cv.schema import (
    Draft,
    LetterParagraph,
    LlmDraft,
    LlmLetter,
    llm_letter_response_schema,
)
from vigie.cv.verify import Rejection
from vigie.llm.openrouter import (
    CHAT_URL,
    REQUIRED_CHAT_PARAMETERS,
    REQUIRED_TOOL_PARAMETERS,
    OpenRouterClient,
    RequestFailed,
    UnexpectedResponse,
    UnreadableResponse,
    Usage,
    chat_body,
    chat_reply,
    chat_usage,
    failure_message,
    inline_refs,
    strict_schema,
    tool_body,
    tool_reply,
)

# À changer avec le fichier du prompt : le rapport et ``cv_runs`` l'enregistrent.
PROMPT_VERSION = "cv_v3"
PROMPT_FILE = f"prompts/{PROMPT_VERSION}.md"
SCHEMA_NAME = "brouillon"
LETTER_SCHEMA_NAME = "lettre"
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
        "retire ou recopie (`null`) ce qui est rejeté, et choisis moins d'accomplissements "
        "ou des reformulations plus courtes si la page 2 déborde."
    )
    return "\n".join(out)


INVALID_MESSAGE = (
    "Ta réponse n'est pas conforme au schéma demandé (JSON illisible, champ manquant, inconnu ou "
    "de type incorrect). Renvoie le brouillon complet, au format demandé."
)


@dataclass(frozen=True)
class Verification:
    """Résultat d'une vérification : rejets (mise en page comprise) et mesures de la composition."""

    rejections: list[Rejection]
    layout: LayoutFeedback


Outcome = Literal["submitted", "best", "base"]


@dataclass(frozen=True)
class WriterResult:
    draft: Draft
    rejections: list[Rejection]  # ceux du brouillon retenu (contenu et mise en page)
    first_rejections: int  # rejets du premier brouillon valide vérifié ou soumis
    verifications: int  # appels de `verifier_brouillon`
    invalid_responses: int  # réponses ou arguments hors schéma, tours sans outil
    usage: Usage = field(default_factory=Usage)
    outcome: Outcome = "submitted"  # soumis, meilleur brouillon vérifié, ou sélection sans LLM


@dataclass(frozen=True)
class LetterResult:
    letter: list[LetterParagraph]
    rejections: list[Rejection]
    first_rejections: int
    repairs: int
    invalid_responses: int
    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class _Outcome[T]:
    value: T
    rejections: list[Rejection]
    first: int
    repairs: int
    invalid: int
    usage: Usage


Checker = Callable[[Draft], list[Rejection]]
Measurer = Callable[[Draft], dict[str, int]]
LetterChecker = Callable[[list[LetterParagraph]], list[Rejection]]


def _json(content: object) -> Any | None:
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        return json.loads(content)
    except ValueError:
        return None


def _unavailable(status: int | None, parameters: Sequence[str]) -> WriterUnavailable:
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


def _converse[T](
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
) -> _Outcome[T]:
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
            raise _unavailable(exc.status, REQUIRED_CHAT_PARAMETERS) from None
        except (UnreadableResponse, UnexpectedResponse):
            reply = None
            payload = {}
        call = chat_usage(payload)
        _add_usage(usage, call)
        if reply is not None and reply.truncated:
            raise WriterTruncated("réponse tronquée : augmenter cv.llm.max_tokens")
        content = reply.content if reply and isinstance(reply.content, str) else ""
        try:
            value = parse(_json(content))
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
    return _Outcome(last[0], last[1], first or 0, usage.calls - 1, invalid, usage)


VERIFY_TOOL = "verifier_brouillon"
SUBMIT_TOOL = "soumettre_brouillon"
MAX_INVALID_TURNS = 2  # tours perdus (réponse illisible, sans outil, arguments invalides) tolérés
NO_TOOL_MESSAGE = (
    f"Chaque tour doit être un appel d'outil : `{VERIFY_TOOL}` pour vérifier, `{SUBMIT_TOOL}` "
    "pour rendre la version finale."
)
LIMIT_MESSAGE = "limite d'appels de vérification atteinte : appelle `soumettre_brouillon`"
UNKNOWN_TOOL_MESSAGE = "outil inconnu"


def tool_definitions(*, can_verify: bool = True) -> list[dict[str, Any]]:
    """Outils déclarés au modèle : schémas stricts à plat (sans ``$ref``) du brouillon rédigé."""
    parameters = strict_schema(
        {
            "type": "object",
            "properties": {"brouillon": inline_refs(LlmDraft.model_json_schema())},
            "required": ["brouillon"],
        }
    )
    verify = {
        "name": VERIFY_TOOL,
        "description": (
            "Vérifie le brouillon (contrôles du vérificateur et mise en page) sans rien produire : "
            "rejets, lignes en trop, place libre et lignes mesurées."
        ),
        "parameters": parameters,
    }
    submit = {
        "name": SUBMIT_TOOL,
        "description": "Rend la version finale du brouillon et termine la rédaction.",
        "parameters": parameters,
    }
    return [verify, submit] if can_verify else [submit]


def verification_result(result: Verification) -> dict[str, Any]:
    """Réponse de l'outil : contrôle et élément en cause pour chaque rejet, jamais le texte de
    l'offre ni le contenu de `cv.yaml`."""
    layout = result.layout
    return {
        "ok": not result.rejections,
        "rejets": [
            {"chemin": r.path, "contrôle": r.control, "élément": r.element}
            for r in result.rejections
        ],
        "lignes_en_trop": {"page1": layout.page1_excess_lines, "page2": layout.page2_excess_lines},
        "free_lines": layout.free_lines,
        "lignes": dict(sorted(layout.lines.items())),
    }


def _tool_message(call_id: str, content: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": json.dumps(content, ensure_ascii=False),
    }


def write_draft(
    context: dict[str, Any],
    base: Draft,
    *,
    api: OpenRouterClient,
    model: str,
    temperature: float,
    max_tokens: int,
    max_tool_calls: int,
    max_total_tokens: int,
    verify: Callable[[Draft], Verification],
) -> WriterResult:
    """Brouillon rédigé par le LLM avec les outils `verifier_brouillon` et `soumettre_brouillon`.

    ``base`` est le brouillon de base (offre, ``cv_hash``, langue, ``gaps``) : le code l'impose à
    chaque brouillon et il sert de repli. La boucle s'arrête à la soumission, après
    ``max_tool_calls`` vérifications, ou quand les jetons cumulés atteignent ``max_total_tokens``
    (contrôlé avant chaque appel). Sans soumission, le brouillon vérifié qui a le moins de rejets
    est retenu (le plus récent à égalité) ; sans aucun brouillon vérifié, ``base``.
    """

    def parse(arguments: str) -> Draft | None:
        data = _json(arguments)
        if not isinstance(data, dict) or "brouillon" not in data:
            return None
        try:
            return LlmDraft.model_validate(data["brouillon"]).to_draft(
                offer_uid=base.offer_uid,
                cv_hash=base.cv_hash,
                language=base.language,
                gaps=base.gaps,
            )
        except ValidationError:
            return None

    messages: list[dict[str, Any]] = [*initial_messages(context)]
    usage = Usage()
    invalid = verifications = tool_turns = 0
    first: int | None = None
    best: tuple[Draft, list[Rejection]] | None = None
    submitted: tuple[Draft, list[Rejection]] | None = None
    for _ in range(max_tool_calls + MAX_INVALID_TURNS + 1):
        if usage.total_tokens >= max_total_tokens:
            break
        body = tool_body(
            model,
            messages,
            tools=tool_definitions(can_verify=verifications < max_tool_calls),
            temperature=temperature,
            max_tokens=max_tokens,
        )
        try:
            payload = api.post(CHAT_URL, body)
            reply = tool_reply(payload)
        except RequestFailed as exc:
            raise _unavailable(exc.status, REQUIRED_TOOL_PARAMETERS) from None
        except (UnreadableResponse, UnexpectedResponse):
            invalid += 1
            continue
        _add_usage(usage, chat_usage(payload))
        if reply.truncated:
            if best is None:
                raise WriterTruncated("réponse tronquée : augmenter cv.llm.max_tokens")
            break
        if not reply.calls:
            invalid += 1
            messages += [
                {"role": "assistant", "content": "…"},
                {"role": "user", "content": NO_TOOL_MESSAGE},
            ]
            continue
        tool_turns += 1
        messages.append(reply.message)
        for call in reply.calls:
            draft = parse(call.arguments)
            if call.name not in (VERIFY_TOOL, SUBMIT_TOOL):
                messages.append(_tool_message(call.id, {"erreur": UNKNOWN_TOOL_MESSAGE}))
            elif call.name == VERIFY_TOOL and verifications >= max_tool_calls:
                messages.append(_tool_message(call.id, {"erreur": LIMIT_MESSAGE}))
            elif draft is None:
                invalid += 1
                messages.append(_tool_message(call.id, {"erreur": INVALID_MESSAGE}))
            else:
                result = verify(draft)
                first = len(result.rejections) if first is None else first
                if call.name == SUBMIT_TOOL:
                    submitted = (draft, result.rejections)
                    break
                verifications += 1
                if best is None or len(result.rejections) <= len(best[1]):
                    best = (draft, result.rejections)
                messages.append(_tool_message(call.id, verification_result(result)))
        if submitted is not None:
            break
    if tool_turns == 0 and invalid:
        raise WriterUnavailable(
            "le modèle n'a appelé aucun outil : il ne gère pas les paramètres exigés "
            f"({', '.join(REQUIRED_TOOL_PARAMETERS)}) ; choisir un autre modèle dans cv.llm.model"
        )
    chosen: tuple[Draft, list[Rejection]]
    outcome: Outcome
    if submitted is not None:
        chosen, outcome = submitted, "submitted"
    elif best is not None:
        chosen, outcome = best, "best"
    else:
        chosen, outcome = (base, verify(base).rejections), "base"
    return WriterResult(chosen[0], chosen[1], first or 0, verifications, invalid, usage, outcome)


def _add_usage(total: Usage, call: Usage) -> None:
    total.calls += call.calls
    total.prompt_tokens += call.prompt_tokens
    total.completion_tokens += call.completion_tokens
    if call.cost is not None:
        total.cost = (total.cost or 0.0) + call.cost


# --- lettre ---------------------------------------------------------------------------------------

LETTER_PROMPT_VERSION = "letter_v1"
LETTER_PARAGRAPHS = 3
STRUCTURE_CONTROL = "Structure"
PHRASES_CONTROL = "Formules"


def forbidden_phrases() -> list[str]:
    """Formules creuses interdites, versionnées avec le prompt (`#` : commentaire)."""
    text = resources.files("vigie.cv").joinpath(f"prompts/{LETTER_PROMPT_VERSION}.phrases.txt")
    lines = text.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def letter_system_prompt() -> str:
    phrases = "\n".join(f"- « {phrase} »" for phrase in forbidden_phrases())
    template = resources.files("vigie.cv").joinpath(f"prompts/{LETTER_PROMPT_VERSION}.md")
    return template.read_text(encoding="utf-8").replace("{{formules_interdites}}", phrases)


def letter_structure_rejections(
    letter: Sequence[LetterParagraph],
) -> list[Rejection]:
    """Trois paragraphes et aucune formule interdite (contrôles propres à la rédaction)."""
    found: list[Rejection] = []
    if len(letter) != LETTER_PARAGRAPHS:
        found.append(Rejection("letter", STRUCTURE_CONTROL, f"{len(letter)} paragraphe(s)"))
    phrases = forbidden_phrases()
    for index, paragraph in enumerate(letter):
        lowered = " ".join(paragraph.text.lower().split())
        found += [
            Rejection(f"letter[{index}]", PHRASES_CONTROL, phrase)
            for phrase in phrases
            if phrase.lower() in lowered
        ]
    return found


def write_letter(
    context: dict[str, Any],
    *,
    api: OpenRouterClient,
    model: str,
    temperature: float,
    max_tokens: int,
    max_repairs: int,
    check: LetterChecker,
) -> LetterResult:
    """Lettre en trois paragraphes ; ``check`` rend les rejets du vérificateur (chemins ``letter``).

    Les contrôles de structure et de formules interdites s'y ajoutent. Aucune identité n'est
    transmise : la signature et les coordonnées viennent du gabarit.
    """
    messages = [
        {"role": "system", "content": letter_system_prompt()},
        {"role": "user", "content": user_message(context)},
    ]

    def parse(data: Any) -> list[LetterParagraph] | None:
        return None if data is None else LlmLetter.model_validate(data).letter

    def verify(letter: list[LetterParagraph]) -> list[Rejection]:
        return [*check(letter), *letter_structure_rejections(letter)]

    outcome = _converse(
        messages,
        api=api,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        max_repairs=max_repairs,
        schema_name=LETTER_SCHEMA_NAME,
        schema=llm_letter_response_schema(),
        parse=parse,
        check=verify,
        repair=lambda _letter, rejections: repair_message(rejections, {}),
    )
    return LetterResult(
        outcome.value,
        outcome.rejections,
        outcome.first,
        outcome.repairs,
        outcome.invalid,
        outcome.usage,
    )

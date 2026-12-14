"""Client OpenRouter commun à ``match`` (juge LLM, embeddings) et à ``cv`` (section 9 de ``cv``).

Ce module ne contient que ce qui est identique pour tous les appelants : le transport (clé,
``POST`` JSON, nouvelles tentatives du client HTTP des sources), les paramètres de confidentialité
des requêtes de conversation, la lecture de la réponse et des jetons, la simplification du schéma
JSON pour le mode strict, et les messages d'erreur fixes. Chaque appelant garde ses propres
exceptions et ses propres messages métier : le comportement de ``match`` est inchangé.

Aucune clé, aucun texte envoyé ni aucune réponse du serveur dans les messages d'erreur ; la clé
n'est jamais journalisée.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import SecretStr

from vigie.radar.http import SourceHttpClient, SourceHttpError

CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
EMBEDDINGS_URL = "https://openrouter.ai/api/v1/embeddings"
# API Decisions (alpha) : modèles de décision, par exemple Jev de TypeSafe (spec ``cv`` section 5).
DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
# Paramètres exigés à chaque requête de conversation : nommés dans le message si le modèle ne les
# permet pas.
REQUIRED_CHAT_PARAMETERS = (
    "response_format (json_schema strict)",
    "provider.require_parameters",
    "provider.data_collection=deny",
)
# Requête à outils (rédaction du CV, section 9 de ``cv``) : paramètres nommés dans le message si le
# modèle ne les permet pas.
REQUIRED_TOOL_PARAMETERS = (
    "tools",
    "tool_choice=required",
    "provider.require_parameters",
    "provider.data_collection=deny",
)


class RequestFailed(Exception):
    """Échec HTTP définitif. ``status`` vaut ``None`` pour une erreur réseau."""

    def __init__(self, status: int | None) -> None:
        super().__init__("requête OpenRouter en échec")
        self.status = status


class UnreadableResponse(Exception):
    """Réponse qui n'est pas du JSON."""


class UnexpectedResponse(Exception):
    """Réponse JSON de forme inattendue. Le message est fixe."""


@dataclass
class Usage:
    """Jetons consommés (entrée et sortie) et nombre d'appels : compteurs seulement."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float | None = None  # coût en crédits si le serveur le donne (sinon ``None``)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class ChatReply:
    """Premier choix d'une réponse de conversation, avant toute validation du contenu."""

    content: object
    finish_reason: object

    @property
    def truncated(self) -> bool:
        """Coupée par ``max_tokens`` : un nouvel essai donnerait la même chose."""
        return self.finish_reason == "length"


class OpenRouterClient:
    """Transport commun : clé en en-tête, ``POST`` JSON, réponse JSON de type objet."""

    def __init__(self, api_key: SecretStr, client: SourceHttpClient | None = None) -> None:
        self._key = api_key
        self._client = client or SourceHttpClient("openrouter")

    def post(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._key.get_secret_value()}"}
        try:
            response = self._client.request("POST", url, json=body, headers=headers)
            payload = response.json()
        except SourceHttpError as exc:
            raise RequestFailed(exc.status_code) from None
        except ValueError:
            raise UnreadableResponse from None
        if not isinstance(payload, dict):
            raise UnexpectedResponse("réponse OpenRouter inattendue")
        return payload


def chat_body(
    model: str,
    messages: list[dict[str, str]],
    *,
    schema_name: str,
    schema: dict[str, Any],
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    """Requête de conversation à sortie structurée stricte, fournisseurs qui conservent les
    données exclus et fournisseurs qui ignorent le schéma exclus."""
    return {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": True, "schema": schema},
        },
        "provider": {"require_parameters": True, "data_collection": "deny"},
    }


def tool_body(
    model: str,
    messages: list[dict[str, Any]],
    *,
    tools: Sequence[dict[str, Any]],
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    """Requête de conversation à outils : chaque tour est un appel d'outil (``tool_choice``
    ``required``), schémas stricts, mêmes règles de confidentialité que ``chat_body``.

    Chaque outil est ``{"name", "description", "parameters"}`` (schéma JSON à plat)."""
    return {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["parameters"],
                    "strict": True,
                },
            }
            for tool in tools
        ],
        "tool_choice": "required",
        "provider": {"require_parameters": True, "data_collection": "deny"},
    }


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON non interprété


@dataclass(frozen=True)
class ToolReply:
    """Appels d'outils du premier choix ; ``message`` est le tour de l'assistant à rejouer."""

    calls: tuple[ToolCall, ...]
    finish_reason: object

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"

    @property
    def message(self) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in self.calls
            ],
        }


def tool_reply(payload: dict[str, Any]) -> ToolReply:
    """Appels d'outils bien formés du premier choix (les autres sont ignorés) ; une liste vide si
    le modèle n'a pas appelé d'outil. ``UnexpectedResponse`` si ``choices`` manque."""
    try:
        choice = payload["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError):
        raise UnexpectedResponse("réponse OpenRouter inattendue (choices absent)") from None
    raw = message.get("tool_calls") if isinstance(message, dict) else None
    calls: list[ToolCall] = []
    for item in raw if isinstance(raw, list) else []:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict):
            continue
        call_id, name, arguments = item.get("id"), function.get("name"), function.get("arguments")
        if isinstance(call_id, str) and isinstance(name, str) and isinstance(arguments, str):
            calls.append(ToolCall(call_id, name, arguments))
    return ToolReply(tuple(calls), choice.get("finish_reason"))


def chat_reply(payload: dict[str, Any]) -> ChatReply:
    """Contenu et motif d'arrêt du premier choix ; ``UnexpectedResponse`` si ``choices`` manque."""
    try:
        choice = payload["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise UnexpectedResponse("réponse OpenRouter inattendue (choices absent)") from None
    return ChatReply(content, choice.get("finish_reason"))


def count_tokens(value: object) -> int:
    """Nombre de jetons renvoyé par l'API : une valeur absente ou invalide compte 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def chat_usage(payload: dict[str, Any]) -> Usage:
    """Jetons d'un appel de conversation (``calls`` vaut 1)."""
    usage = payload.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost")
    return Usage(
        calls=1,
        prompt_tokens=count_tokens(usage.get("prompt_tokens")),
        completion_tokens=count_tokens(usage.get("completion_tokens")),
        cost=float(cost) if isinstance(cost, int | float) and not isinstance(cost, bool) else None,
    )


def failure_message(status: int | None, *, other: str) -> str:
    """Message fixe selon le code HTTP : jamais le corps de la réponse ni un texte envoyé.

    ``other`` est le message de l'appelant pour les autres codes (il sait quels paramètres il
    envoie) ; ``status`` vaut ``None`` pour une erreur réseau.
    """
    if status in (401, 403):
        return f"OpenRouter a refusé la clé OPENROUTER_API_KEY (HTTP {status})"
    if status == 402:
        return "OpenRouter : crédits insuffisants sur le compte (HTTP 402)"
    if status == 429:
        return "OpenRouter : limite de débit atteinte (HTTP 429)"
    if status is not None:
        return other.format(status=status)
    return "OpenRouter injoignable (erreur réseau)"


# Mots-clés du schéma que les modes stricts des fournisseurs ne gèrent pas tous : ils sont retirés
# de la requête ; les bornes sont vérifiées localement par le modèle pydantic.
_UNSUPPORTED = {
    "title", "default", "description", "minimum", "maximum", "minItems", "maxItems",
    "minLength", "maxLength", "format", "pattern", "$defs",
}  # fmt: skip


def _strictify(node: Any) -> Any:
    if isinstance(node, dict):
        cleaned = {
            k: _strictify_properties(v) if k == "properties" else _strictify(v)
            for k, v in node.items()
            if k not in _UNSUPPORTED
        }
        if cleaned.get("type") == "object" and "properties" in cleaned:
            cleaned["required"] = list(cleaned["properties"])
            cleaned["additionalProperties"] = False
        return cleaned
    if isinstance(node, list):
        return [_strictify(item) for item in node]
    return node


def _strictify_properties(properties: Any) -> Any:
    """Noms de propriétés jamais filtrés : une propriété ``title`` n'est pas le mot-clé."""
    return {name: _strictify(definition) for name, definition in properties.items()}


def inline_refs(json_schema: dict[str, Any]) -> dict[str, Any]:
    """Remplace chaque ``$ref`` local (``#/$defs/X``) par sa définition et retire ``$defs``.

    ``strict_schema`` retire ``$defs`` : un schéma imbriqué (modèle pydantic contenant d'autres
    modèles) doit donc être mis à plat avant. Une référence cyclique est refusée.
    """
    definitions = json_schema.get("$defs", {})

    def resolve(node: Any, stack: tuple[str, ...]) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str):
                name = ref.removeprefix("#/$defs/")
                if name in stack or name not in definitions:
                    raise ValueError("schéma JSON : référence cyclique ou inconnue")
                merged = {**definitions[name], **{k: v for k, v in node.items() if k != "$ref"}}
                return resolve(merged, (*stack, name))
            return {k: resolve(v, stack) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(item, stack) for item in node]
        return node

    return dict(resolve(json_schema, ()))


def strict_schema(json_schema: dict[str, Any]) -> dict[str, Any]:
    """Schéma JSON simplifié pour le mode strict : mots-clés non gérés retirés, champs tous
    requis, propriétés supplémentaires interdites."""
    return dict(_strictify(json_schema))

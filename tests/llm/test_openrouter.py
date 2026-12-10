"""Client OpenRouter commun (``vigie.llm.openrouter``) : transport, requête, réponse, erreurs."""

import json
from typing import Any

import httpx
import pytest
import respx
from pydantic import BaseModel, Field, SecretStr

from vigie.llm.openrouter import (
    CHAT_URL,
    EMBEDDINGS_URL,
    ChatReply,
    OpenRouterClient,
    RequestFailed,
    UnexpectedResponse,
    UnreadableResponse,
    Usage,
    chat_body,
    chat_reply,
    chat_usage,
    count_tokens,
    failure_message,
    strict_schema,
)
from vigie.radar.http import SourceHttpClient

KEY = "cle-fictive-pour-les-tests"


def client() -> OpenRouterClient:
    http = SourceHttpClient("openrouter", min_interval=0, sleep=lambda _s: None)
    return OpenRouterClient(SecretStr(KEY), http)


def test_urls() -> None:
    assert CHAT_URL == "https://openrouter.ai/api/v1/chat/completions"
    assert EMBEDDINGS_URL == "https://openrouter.ai/api/v1/embeddings"


# --- transport -----------------------------------------------------------------------------------


@respx.mock
def test_post_sends_the_key_in_the_header_and_the_body_as_json() -> None:
    route = respx.post(CHAT_URL).mock(return_value=httpx.Response(200, json={"ok": 1}))
    assert client().post(CHAT_URL, {"a": 1}) == {"ok": 1}
    request = route.calls.last.request
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {"a": 1}


@respx.mock
@pytest.mark.parametrize("status", [401, 402, 404, 429])
def test_http_errors_carry_only_the_status(status: int) -> None:
    respx.post(CHAT_URL).mock(return_value=httpx.Response(status, text=f"secret {KEY} corps"))
    with pytest.raises(RequestFailed) as caught:
        client().post(CHAT_URL, {})
    assert caught.value.status == status
    assert KEY not in str(caught.value) and "corps" not in str(caught.value)


@respx.mock
def test_network_error_has_no_status() -> None:
    respx.post(CHAT_URL).mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(RequestFailed) as caught:
        client().post(CHAT_URL, {})
    assert caught.value.status is None


@respx.mock
def test_unreadable_and_unexpected_responses() -> None:
    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, text="pas du json"))
    with pytest.raises(UnreadableResponse):
        client().post(CHAT_URL, {})
    respx.post(CHAT_URL).mock(return_value=httpx.Response(200, json=[1, 2]))
    with pytest.raises(UnexpectedResponse, match="inattendue"):
        client().post(CHAT_URL, {})


# --- requête de conversation ----------------------------------------------------------------------


def test_chat_body_requires_the_schema_and_denies_data_collection() -> None:
    body = chat_body(
        "fournisseur/modele",
        [{"role": "user", "content": "x"}],
        schema_name="brouillon",
        schema={"type": "object"},
        temperature=0.2,
        max_tokens=300,
    )
    assert body == {
        "model": "fournisseur/modele",
        "messages": [{"role": "user", "content": "x"}],
        "temperature": 0.2,
        "max_tokens": 300,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "brouillon", "strict": True, "schema": {"type": "object"}},
        },
        "provider": {"require_parameters": True, "data_collection": "deny"},
    }


# --- réponse -------------------------------------------------------------------------------------


def test_chat_reply_reads_the_first_choice() -> None:
    payload = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
    reply = chat_reply(payload)
    assert reply == ChatReply("{}", "stop") and not reply.truncated
    cut = chat_reply({"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]})
    assert cut.truncated
    assert chat_reply({"choices": [{"message": {"content": None}}]}).finish_reason is None


@pytest.mark.parametrize("payload", [{}, {"choices": []}, {"choices": [1]}, {"choices": [{}]}])
def test_chat_reply_rejects_a_malformed_payload(payload: dict[str, Any]) -> None:
    with pytest.raises(UnexpectedResponse, match="choices absent"):
        chat_reply(payload)


def test_token_counts_ignore_invalid_values() -> None:
    assert count_tokens(12) == 12 and count_tokens(0) == 0
    for invalid in (-1, True, 1.5, "3", None):
        assert count_tokens(invalid) == 0


def test_chat_usage_counts_one_call() -> None:
    payload = {"usage": {"prompt_tokens": 10, "completion_tokens": 4}}
    usage = chat_usage(payload)
    assert usage == Usage(calls=1, prompt_tokens=10, completion_tokens=4)
    assert usage.total_tokens == 14
    assert chat_usage({"usage": "x"}) == Usage(calls=1)
    assert chat_usage({}) == Usage(calls=1)


# --- messages d'erreur ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "OpenRouter a refusé la clé OPENROUTER_API_KEY (HTTP 401)"),
        (403, "OpenRouter a refusé la clé OPENROUTER_API_KEY (HTTP 403)"),
        (402, "OpenRouter : crédits insuffisants sur le compte (HTTP 402)"),
        (429, "OpenRouter : limite de débit atteinte (HTTP 429)"),
        (500, "autre (HTTP 500)"),
        (None, "OpenRouter injoignable (erreur réseau)"),
    ],
)
def test_failure_messages_are_fixed(status: int | None, expected: str) -> None:
    assert failure_message(status, other="autre (HTTP {status})") == expected


# --- schéma strict --------------------------------------------------------------------------------


class _Inner(BaseModel):
    name: str = Field(min_length=1, max_length=10, description="doc")


class _Outer(BaseModel):
    items: list[_Inner] = Field(max_length=3)
    score: int = Field(ge=0, le=100, default=5)


def test_strict_schema_drops_unsupported_keywords_and_closes_objects() -> None:
    schema = strict_schema(
        {
            "type": "object",
            "title": "T",
            "properties": {
                "a": {"type": "integer", "minimum": 0, "default": 1},
                "b": {"type": "array", "items": {"type": "object", "properties": {"c": {}}}},
            },
        }
    )
    assert schema["required"] == ["a", "b"] and schema["additionalProperties"] is False
    assert schema["properties"]["a"] == {"type": "integer"}
    inner = schema["properties"]["b"]["items"]
    assert inner["required"] == ["c"] and inner["additionalProperties"] is False
    assert "title" not in schema


def test_strict_schema_of_a_pydantic_model_has_no_bounds() -> None:
    schema = strict_schema(_Outer.model_json_schema())
    text = str(schema)
    assert "maxItems" not in text and "minimum" not in text and "default" not in text
    assert schema["required"] == ["items", "score"]


def test_strict_schema_keeps_properties_named_like_keywords() -> None:
    class Titled(BaseModel):
        title: str | None
        description: str = Field(description="texte")
        format: str

    schema = strict_schema(Titled.model_json_schema())
    assert list(schema["properties"]) == ["title", "description", "format"]
    assert schema["required"] == ["title", "description", "format"]
    assert "texte" not in str(schema)  # le mot-clé `description`, lui, est retiré
    assert schema["properties"]["title"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}


# --- inline_refs ---------------------------------------------------------------------------------


def test_inline_refs_resolves_nested_definitions() -> None:
    from vigie.llm.openrouter import inline_refs

    schema = {
        "$defs": {
            "A": {"type": "object", "properties": {"b": {"$ref": "#/$defs/B"}}},
            "B": {"type": "string"},
        },
        "type": "object",
        "properties": {
            "a": {"$ref": "#/$defs/A"},
            "l": {"type": "array", "items": {"$ref": "#/$defs/B"}},
        },
    }
    result = inline_refs(schema)
    assert "$defs" not in result and "$ref" not in json.dumps(result)
    assert result["properties"]["a"]["properties"]["b"] == {"type": "string"}
    assert result["properties"]["l"]["items"] == {"type": "string"}
    assert "$defs" in schema  # l'entrée n'est pas modifiée


@pytest.mark.parametrize(
    "defs",
    [{"A": {"$ref": "#/$defs/A"}}, {"A": {"$ref": "#/$defs/Inconnu"}}],
)
def test_inline_refs_rejects_cycles_and_unknown_references(defs: dict[str, Any]) -> None:
    from vigie.llm.openrouter import inline_refs

    with pytest.raises(ValueError, match="référence cyclique ou inconnue"):
        inline_refs({"$defs": defs, "properties": {"a": {"$ref": "#/$defs/A"}}})

"""Client de l'API Decisions : requête, réponses lues, « non répondu », usage, erreurs."""

import json
import logging
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from vigie.llm import decisions
from vigie.llm.decisions import (
    DecisionsClient,
    DecisionsError,
    DecisionUsage,
    decisions_body,
    noul_question,
    score_question,
)
from vigie.llm.openrouter import DECISIONS_URL
from vigie.radar.http import SourceHttpClient

KEY = "sk-or-cle-de-test-secrete"
MODEL = "fournisseur-fictif/decision-un"
DATED = "fournisseur-fictif/decision-un-20261014"
NOUL = noul_question("Question ?", "oui", "non")
SCORE = score_question("Niveau ?", ["rien", "faible", "utile", "fort", "décisif"])


def client() -> DecisionsClient:
    http = SourceHttpClient("openrouter", min_interval=0, sleep=lambda _s: None)
    return DecisionsClient(SecretStr(KEY), http)


def reply(answers: dict[str, Any], **extra: Any) -> httpx.Response:
    payload = {
        "id": "gen-dec-1",
        "model": DATED,
        "provider": "Fictif",
        "answers": answers,
        "usage": {"input_tokens": 335, "output_tokens": 4, "cost": 0.000014},
        **extra,
    }
    return httpx.Response(200, json=payload)


@respx.mock
def test_request_carries_model_state_questions_and_privacy() -> None:
    route = respx.post(DECISIONS_URL).mock(
        return_value=reply({"q": {"type": "noul", "noul": 0.88}})
    )
    decision = client().decide(MODEL, {"offre": "texte", "version_1": "mission"}, {"q": NOUL})
    request = route.calls[0].request
    body = json.loads(request.content)
    assert body == {
        "model": MODEL,
        "state": {"offre": "texte", "version_1": "mission"},
        "questions": {
            "q": {
                "type": "noul",
                "instructions": "Question ?",
                "criteria": {"true": "oui", "false": "non"},
            }
        },
        "provider": {"data_collection": "deny"},
    }
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert decision.model == DATED  # version datée renvoyée par l'API
    assert decision.answers["q"].value == pytest.approx(0.88)
    assert decision.answers["q"].confidence is None  # pas de confidence pour noul


def test_data_collection_option_can_be_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decisions, "SEND_DATA_COLLECTION_DENY", False)
    assert "provider" not in decisions_body(MODEL, {}, {})


@respx.mock
def test_score_is_the_position_scaled_to_0_1_with_optional_confidence() -> None:
    answers = {
        "a": {"type": "score", "score": 3.0, "probabilities": {"3": 1.0}, "confidence": 0.7},
        "b": {"type": "score", "score": 0, "confidence": "haute"},
        "c": {"type": "score", "score": 4},
    }
    respx.post(DECISIONS_URL).mock(return_value=reply(answers))
    result = client().decide(MODEL, {}, {"a": SCORE, "b": SCORE, "c": SCORE}).answers
    assert (result["a"].value, result["a"].confidence) == (0.75, 0.7)
    assert (result["b"].value, result["b"].confidence) == (0.0, None)
    assert result["c"].value == 1.0


@respx.mock
@pytest.mark.parametrize(
    "raw",
    [
        None,  # absente de `answers`
        {"type": "refusal"},
        {"type": "choice", "choice": "x"},  # type inattendu
        {"type": "noul", "noul": 1.2},  # hors de 0 à 1
        {"type": "noul", "noul": -0.1},
        {"type": "noul", "noul": "0,5"},
        {"type": "noul", "noul": True},
        {"type": "noul", "noul": float("nan")},
        {"type": "noul"},
        "oui",
    ],
)
def test_unanswered_questions_are_never_read_as_a_verdict(raw: object) -> None:
    answers = {"autre": {"type": "noul", "noul": 0.5}}
    if raw is not None:
        answers["q"] = raw  # type: ignore[assignment]
    respx.post(DECISIONS_URL).mock(
        return_value=httpx.Response(
            200, content=json.dumps({"model": DATED, "answers": answers}, allow_nan=True)
        )
    )
    result = client().decide(MODEL, {}, {"q": NOUL, "autre": NOUL}).answers
    assert result["q"].value is None
    assert result["autre"].value == 0.5


@respx.mock
def test_score_outside_the_levels_is_unanswered() -> None:
    respx.post(DECISIONS_URL).mock(
        return_value=reply(
            {"q": {"type": "score", "score": 9}, "r": {"type": "score", "score": -1}}
        )
    )
    result = client().decide(MODEL, {}, {"q": SCORE, "r": SCORE}).answers
    assert result["q"].value is None and result["r"].value is None


@respx.mock
def test_usage_is_recorded_per_call_and_summed() -> None:
    respx.post(DECISIONS_URL).mock(return_value=reply({"q": {"type": "noul", "noul": 0.1}}))
    api = client()
    first = api.decide(MODEL, {}, {"q": NOUL})
    api.decide(MODEL, {}, {"q": NOUL})
    assert (first.usage.calls, first.usage.input_tokens, first.usage.output_tokens) == (1, 335, 4)
    assert first.usage.cost == pytest.approx(0.000014)
    assert (api.usage.calls, api.usage.input_tokens) == (2, 670)
    assert api.usage.cost == pytest.approx(0.000028)


@respx.mock
def test_missing_or_invalid_usage_counts_nothing() -> None:
    body = {"model": DATED, "answers": {}, "usage": {"input_tokens": -3, "cost": "gratuit"}}
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=body))
    api = client()
    api.decide(MODEL, {}, {})
    assert (api.usage.input_tokens, api.usage.cost) == (0, None)
    body.pop("usage")
    api.decide(MODEL, {}, {})
    assert api.usage.calls == 2


def test_usage_add_keeps_an_unknown_cost_unknown() -> None:
    total = DecisionUsage()
    total.add(DecisionUsage(calls=1, input_tokens=2))
    assert total.cost is None


def test_question_builders_validate() -> None:
    assert noul_question("i", "y", "n")["criteria"] == {"true": "y", "false": "n"}
    with pytest.raises(ValueError):
        score_question("i", ["un seul"])


@respx.mock
@pytest.mark.parametrize(
    ("status", "needle"),
    [
        (401, "OPENROUTER_API_KEY"),
        (402, "crédits"),
        (429, "débit"),
        (400, "Decisions (HTTP 400)"),
        (503, "Decisions (HTTP 503)"),
    ],
)
def test_http_errors_give_fixed_messages_without_the_response(status: int, needle: str) -> None:
    respx.post(DECISIONS_URL).mock(
        return_value=httpx.Response(status, text="texte-secret-de-l-offre")
    )
    with pytest.raises(DecisionsError) as exc:
        client().decide(MODEL, {"offre": "texte-secret-de-l-offre"}, {"q": NOUL})
    assert needle in str(exc.value)
    assert "texte-secret" not in str(exc.value) and KEY not in str(exc.value)


@respx.mock
def test_network_error_unreadable_and_unexpected_responses() -> None:
    respx.post(DECISIONS_URL).mock(side_effect=httpx.ConnectError("boum"))
    with pytest.raises(DecisionsError, match="injoignable"):
        client().decide(MODEL, {}, {"q": NOUL})
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, text="pas du json"))
    with pytest.raises(DecisionsError, match="illisible"):
        client().decide(MODEL, {}, {"q": NOUL})
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=["liste"]))
    with pytest.raises(DecisionsError, match="inattendue"):
        client().decide(MODEL, {}, {"q": NOUL})
    for payload in ({"answers": {}}, {"model": DATED}, {"model": "", "answers": {}}):
        respx.post(DECISIONS_URL).mock(return_value=httpx.Response(200, json=payload))
        with pytest.raises(DecisionsError, match="inattendue"):
            client().decide(MODEL, {}, {"q": NOUL})


@respx.mock
def test_the_key_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    respx.post(DECISIONS_URL).mock(return_value=reply({"q": {"type": "noul", "noul": 0.3}}))
    with caplog.at_level(logging.DEBUG):
        client().decide(MODEL, {"offre": "x"}, {"q": NOUL})
    assert KEY not in caplog.text

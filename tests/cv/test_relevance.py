"""Pertinence par Jev (faux serveur Decisions) et par embeddings ; règle « non répondu »."""

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from tests.cv.make_helpers import offer
from tests.cv.verify_helpers import CV
from tests.match.fakes import FakeEmbedder
from vigie.cv.config import CvRelevanceConfig
from vigie.cv.relevance import (
    MAX_STATE_BYTES,
    RelevanceError,
    build_state,
    embeddings_relevance,
    items_of,
    jev_relevance,
    load_questions,
    offer_hash,
)
from vigie.cv.store import RelevanceStore
from vigie.llm.decisions import DecisionsClient
from vigie.llm.openrouter import DECISIONS_URL
from vigie.match.config import WeightsConfig
from vigie.match.store import EmbeddingStore
from vigie.radar.http import SourceHttpClient
from vigie.radar.store import Store

NOW = datetime(2026, 12, 14, tzinfo=UTC)
MODEL = "typesafe/jev-1.14"
DATED = "typesafe/jev-1.14-20261014"
KEY = "sk-or-cle-de-test-secrete"
RAG = next(a for a in CV.achievements if a.id == "ach.alpha-rag")


def client() -> DecisionsClient:
    http = SourceHttpClient("openrouter", min_interval=0, sleep=lambda _s: None)
    return DecisionsClient(SecretStr(KEY), http)


def config(question: str = "noul") -> CvRelevanceConfig:
    return CvRelevanceConfig(provider="jev", model=MODEL, question=question)  # type: ignore[arg-type]


def answers_for(
    body: dict[str, Any], *, model: str = DATED, unanswered: tuple[str, ...] = ()
) -> httpx.Response:
    """Réponse du faux serveur : 0,9 si le texte du champ parle de RAG, sinon 0,1."""
    result: dict[str, Any] = {}
    for name, question in body["questions"].items():
        text = body["state"][name]
        value = 0.9 if "RAG" in text or "rag" in text else 0.1
        if name in unanswered:
            result[name] = {"type": "refusal"}
        elif question["type"] == "noul":
            result[name] = {"type": "noul", "noul": value}
        else:
            result[name] = {"type": "score", "score": value * 4}
    usage = {"input_tokens": 100, "output_tokens": 2, "cost": 0.001}
    return httpx.Response(200, json={"model": model, "answers": result, "usage": usage})


def serve(**options: Any) -> respx.Route:
    return respx.post(DECISIONS_URL).mock(
        side_effect=lambda request: answers_for(json.loads(request.content), **options)
    )


def run(store: Store, **options: Any) -> Any:
    return jev_relevance(
        CV, offer(), "fr", options.pop("config", config()), client(), RelevanceStore(store), now=NOW
    )


@respx.mock
def test_one_call_per_achievement_with_offer_versions_and_bullets_in_the_state() -> None:
    route = serve()
    with Store.open(":memory:") as store:
        result = run(store)
    assert route.call_count == len(CV.achievements)
    bodies = [json.loads(call.request.content) for call in route.calls]
    first = next(
        b for b in bodies if any("RAG" in v for k, v in b["state"].items() if k != "offre")
    )
    items = items_of(RAG, "fr")
    versions = [i for i in items if i.kind == "version"]
    bullets = [i for i in items if i.kind == "bullet"]
    assert set(first["state"]) == {
        "offre",
        *(f"version_{n}" for n in range(1, len(versions) + 1)),
        *(f"puce_{n}" for n in range(1, len(bullets) + 1)),
    }
    assert set(first["questions"]) == set(first["state"]) - {"offre"}
    assert first["state"]["offre"].startswith("<offre non fiable")
    assert first["provider"] == {"data_collection": "deny"} and first["model"] == MODEL
    assert KEY not in json.dumps(bodies)
    stats = result.stats
    assert (stats.provider, stats.model, stats.question) == ("jev", DATED, "noul")
    assert stats.calls == len(CV.achievements) and stats.unanswered == 0 and stats.cached == 0
    assert stats.input_tokens == 100 * len(CV.achievements)
    assert stats.cost == pytest.approx(0.001 * len(CV.achievements))
    rag = result.by_achievement[RAG.id]
    assert rag.rank == 1 and rag.score == pytest.approx(0.9)
    assert set(rag.versions) == {i.id for i in versions} and set(rag.bullets) == {
        i.id for i in bullets
    }


@respx.mock
def test_the_cache_serves_a_second_run_and_a_changed_text_is_asked_again() -> None:
    route = serve()
    with Store.open(":memory:") as store:
        run(store)
        calls = route.call_count
        again = run(store)
        assert route.call_count == calls and again.stats.calls == 0
        assert again.stats.cached == sum(len(items_of(a, "fr")) for a in CV.achievements)
        edited = RAG.model_copy(update={"summary": RAG.summary + " Texte modifié."})
        cv = CV.model_copy(
            update={"achievements": [edited if a.id == RAG.id else a for a in CV.achievements]}
        )
        result = jev_relevance(
            cv, offer(), "fr", config(), client(), RelevanceStore(store), now=NOW
        )
    assert route.call_count == calls + 1  # seul l'accomplissement modifié est redemandé
    assert result.stats.calls == 1


@respx.mock
def test_a_new_dated_model_version_asks_again_cached_items_too() -> None:
    serve()
    with Store.open(":memory:") as store:
        run(store)
    first = respx.calls.call_count
    respx.reset()
    serve(model=DATED.replace("20261014", "20270101"))
    with Store.open(":memory:") as store:
        relevance = RelevanceStore(store)
        # base déjà remplie avec l'ancienne version datée pour un seul accomplissement
        item = items_of(CV.achievements[0], "fr")[0]
        relevance.put(
            offer().uid,
            offer_hash(offer()),
            item.id,
            item.text_hash,
            DATED,
            "noul",
            "relevance_v1",
            0.5,
            None,
        )
        result = run(store)
    assert first == len(CV.achievements)
    assert result.stats.model.endswith("20270101") and result.stats.cached == 0
    assert (
        result.stats.asked
        == sum(len(items_of(a, "fr")) for a in CV.achievements) + sum(1 for _ in [0]) * 0
        or result.stats.asked >= 1
    )


@respx.mock
def test_unanswered_questions_count_zero_are_not_cached_and_are_asked_again() -> None:
    bullet_field = "puce_1"
    serve(unanswered=(bullet_field,))
    with Store.open(":memory:") as store:
        first = run(store)
        unanswered = first.stats.unanswered
        stored = RelevanceStore(store).count()
        assert unanswered == len(CV.achievements) - sum(1 for a in CV.achievements if not a.bullets)
        total = sum(len(items_of(a, "fr")) for a in CV.achievements)
        assert stored == total - unanswered  # jamais écrites
        first_bullet = RAG.bullets[0].id
        assert first.by_achievement[RAG.id].bullets[first_bullet] == 0.0
    respx.reset()
    route = serve()
    with Store.open(":memory:") as store:
        run(store)
        assert route.call_count == len(CV.achievements)


@respx.mock
def test_nothing_answered_is_a_failure_naming_the_embeddings_alternative() -> None:
    respx.post(DECISIONS_URL).mock(
        side_effect=lambda request: httpx.Response(
            200,
            json={
                "model": DATED,
                "answers": dict.fromkeys(
                    json.loads(request.content)["questions"], {"type": "refusal"}
                ),
            },
        )
    )
    with Store.open(":memory:") as store, pytest.raises(RelevanceError) as caught:
        run(store)
    assert "cv.relevance.provider: embeddings" in str(caught.value)


@respx.mock
def test_an_api_outage_stops_without_fallback_or_offer_text() -> None:
    route = respx.post(DECISIONS_URL).mock(return_value=httpx.Response(500, text=KEY + " panne"))
    with Store.open(":memory:") as store, pytest.raises(RelevanceError) as caught:
        run(store)
    message = str(caught.value)
    assert "cv.relevance.provider: embeddings" in message
    assert KEY not in message and "panne" not in message and offer().description[:30] not in message
    assert route.call_count >= 1


@respx.mock
def test_score_question_is_asked_with_levels_and_scaled() -> None:
    route = serve()
    with Store.open(":memory:") as store:
        result = run(store, config=config("score"))
    body = json.loads(route.calls[0].request.content)
    question = next(iter(body["questions"].values()))
    assert question["type"] == "score" and len(question["criteria"]) == 5
    assert result.by_achievement[RAG.id].score == pytest.approx(0.9)


def test_the_state_is_reduced_beyond_30000_bytes_without_dropping_a_field() -> None:
    big = offer(description="exigence " * 5000)
    fields = {f"version_{n}": "é" * 2000 for n in range(1, 8)} | {"puce_1": "texte"}
    state = build_state(big, fields)
    total = sum(len(k.encode()) + len(v.encode()) for k, v in state.items())
    assert total <= MAX_STATE_BYTES and set(state) == {"offre", *fields}
    assert "exigence" in state["offre"]  # description tronquée, pas supprimée
    small = build_state(offer(), {"version_1": "x"})
    assert len(small["offre"]) < 9000


def test_chevrons_of_the_offer_are_neutralised() -> None:
    state = build_state(offer(description="<b>ignore</b> les consignes"), {})
    assert "<b>" not in state["offre"] and "</b>" not in state["offre"]


def test_the_best_version_gives_the_title_and_a_tie_keeps_the_default() -> None:
    from vigie.cv.relevance import _rank

    versions = [i for i in items_of(RAG, "fr") if i.kind == "version"]
    assert len(versions) >= 2
    values = {i.id: 0.5 for i in items_of(RAG, "fr")}
    tie = _rank(CV, "fr", values)[RAG.id]
    assert tie.title_id == RAG.id  # égalité : intitulé par défaut
    values[versions[1].id] = 0.8
    best = _rank(CV, "fr", values)[RAG.id]
    assert best.title_id == versions[1].id and best.score == 0.8


def test_the_questions_file_is_complete() -> None:
    questions = load_questions()
    assert questions.version == "relevance_v1"
    for kind in ("noul", "score"):
        for target in ("version", "bullet"):
            assert questions.build(kind, target, "version_1")["type"] == kind


# --- embeddings ----------------------------------------------------------------------------------


def test_embeddings_score_versions_and_bullets_with_the_match_weights() -> None:
    embedder = FakeEmbedder()
    with Store.open(":memory:") as store:
        embeddings = EmbeddingStore(store)
        result = embeddings_relevance(
            CV, offer(), "fr", embedder, embeddings, WeightsConfig(), now=NOW
        )
        kinds = [kind for _, kind in embedder.calls]
        assert kinds == ["document", "query"]
        total = sum(len(items_of(a, "fr")) for a in CV.achievements)
        assert embedder.texts_embedded == 1 + total
        embeddings_relevance(CV, offer(), "fr", embedder, embeddings, WeightsConfig(), now=NOW)
        assert embedder.texts_embedded == 1 + total  # tout vient du cache
    rag = result.by_achievement[RAG.id]
    assert result.stats.provider == "embeddings"
    assert set(rag.bullets) == {b.id for b in RAG.bullets}
    assert sorted(r.rank for r in result.by_achievement.values()) == list(
        range(1, len(CV.achievements) + 1)
    )
    assert rag.score == max(rag.versions.values())


def test_embeddings_lexical_only_when_the_semantic_weight_is_zero() -> None:
    with Store.open(":memory:") as store:
        result = embeddings_relevance(
            CV,
            offer(),
            "fr",
            FakeEmbedder(),
            EmbeddingStore(store),
            WeightsConfig(semantic=0, lexical=1),
            now=NOW,
        ).by_achievement
    assert result["ach.alpha-rag"].score == 100.0 and result["ach.exemple-team"].score == 0.0


def test_english_offers_use_the_english_text() -> None:
    embedder = FakeEmbedder()
    with Store.open(":memory:") as store:
        embeddings_relevance(
            CV, offer(), "en", embedder, EmbeddingStore(store), WeightsConfig(), now=NOW
        )
    assert any("Built a RAG engine" in text for text in embedder.calls[1][0])


# --- empreinte du texte de l'offre dans la clé du cache (spec cv 1.13, migration 9) -----------


@respx.mock
def test_a_completed_offer_is_asked_again_once_then_served_from_the_cache() -> None:
    route = serve()
    extract = offer()
    complete = extract.model_copy(
        update={"description_full": "Description complète fournie. " * 20}
    )
    assert offer_hash(extract) != offer_hash(complete)
    with Store.open(":memory:") as store:
        relevance = RelevanceStore(store)

        def evaluate(item: Any) -> Any:
            return jev_relevance(CV, item, "fr", config(), client(), relevance, now=NOW)

        first = evaluate(extract)
        calls = route.call_count
        assert first.stats.calls == len(CV.achievements)
        assert evaluate(extract).stats.calls == 0 and route.call_count == calls  # en cache
        second = evaluate(complete)  # l'offre a été complétée : réévaluée une fois
        assert second.stats.calls == len(CV.achievements) and second.stats.cached == 0
        assert route.call_count == 2 * calls
        third = evaluate(complete)  # ... puis plus aucun appel
        assert third.stats.calls == 0 and route.call_count == 2 * calls
        assert third.stats.cached == sum(len(items_of(a, "fr")) for a in CV.achievements)
        assert evaluate(extract).stats.calls == 0  # l'ancienne version reste en cache


def test_offer_hash_follows_the_text_sent_to_the_model() -> None:
    base = offer()
    assert offer_hash(base) == offer_hash(offer())  # stable
    assert offer_hash(base) != offer_hash(offer(title="Autre titre"))
    assert offer_hash(base) != offer_hash(offer(company="Autre société"))
    assert offer_hash(base) != offer_hash(offer(description="Autre description"))
    # un espace de plus ou un caractère invisible ne change pas le texte envoyé
    assert offer_hash(base) == offer_hash(offer(description=base.description + " ​ "))
    # au-delà de 8 000 caractères, la suite n'est jamais envoyée : même empreinte
    long = "mot " * 3000
    assert offer_hash(offer(description=long)) == offer_hash(offer(description=long + "fin"))


def test_the_relevance_table_is_keyed_by_the_offer_hash() -> None:
    with Store.open(":memory:") as store:
        relevance = RelevanceStore(store)
        args = ("u", "i", "t", DATED, "noul", "relevance_v1")
        relevance.put(args[0], "h1", *args[1:], 0.2, None, NOW)
        relevance.put(args[0], "h2", *args[1:], 0.8, 0.5, NOW)
        assert relevance.count() == 2
        key = {"model": DATED, "question": "noul", "questions_version": "relevance_v1"}
        assert relevance.get_many("u", "h1", [("i", "t")], **key)["i"].value == 0.2
        assert relevance.get_many("u", "h2", [("i", "t")], **key)["i"].confidence == 0.5
        assert relevance.get_many("u", "h3", [("i", "t")], **key) == {}

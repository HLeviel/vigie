"""Pertinence par Jev dans les commandes : make, check, rapport, base de données, panne."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from tests.cv.make_helpers import invoke, prepare_environment
from tests.cv.test_relevance import answers_for
from tests.cv.test_relevance import config as jev_config
from tests.cv.test_select import dated_cv
from vigie.cv.config import CvConfig
from vigie.cv.evaluation.command import relevance_label
from vigie.cv.measure import Measures, Page2Budget
from vigie.cv.relevance import Relevance
from vigie.cv.select import select_base
from vigie.cv.store import CvRunStore
from vigie.llm.openrouter import DECISIONS_URL
from vigie.radar.store import Store

MODEL = "typesafe/jev-1.14"
DATED = "typesafe/jev-1.14-20261014"
KEY = "sk-or-cle-de-test-secrete"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    return prepare_environment(tmp_path, monkeypatch, jev=MODEL)


def uid_of(env: dict[str, Any]) -> str:
    return str(env["offers"][0].uid)


def serve(**options: Any) -> respx.Route:
    return respx.post(DECISIONS_URL).mock(
        side_effect=lambda request: answers_for(json.loads(request.content), **options)
    )


@respx.mock
def test_make_without_llm_asks_jev_and_records_counters_only(env: dict[str, Any]) -> None:
    route = serve()
    result = invoke(env, "make", uid_of(env), "--no-llm")
    assert result.exit_code == 0, result.output
    assert route.call_count > 0
    assert f"pertinence : Jev {DATED}" in result.output and "0 sans réponse" in result.output
    assert KEY not in result.output
    report = json.loads((env["dir"] / "out" / "cv" / "rapport.json").read_text(encoding="utf-8"))
    relevance = report["relevance"]
    assert relevance["provider"] == "jev" and relevance["model"] == DATED
    assert relevance["calls"] == route.call_count and relevance["unanswered"] == 0
    assert relevance["tokens_in"] == 100 * route.call_count and relevance["cost"] > 0
    assert "descr" not in json.dumps(relevance)
    with Store.open(env["db"]) as store:
        (run,) = CvRunStore(store).list_for(uid_of(env))
    assert (run.relevance_provider, run.relevance_model) == ("jev", DATED)
    assert run.relevance_calls == route.call_count and run.relevance_unanswered == 0
    assert run.relevance_tokens == 100 * route.call_count and run.relevance_cost
    assert run.prompt_version == "relevance_v1"  # sans LLM de rédaction : seulement les questions
    calls = route.call_count
    again = invoke(env, "make", uid_of(env), "--no-llm", "--output", str(env["dir"] / "deux"))
    assert again.exit_code == 0 and route.call_count == calls  # tout vient du cache


@respx.mock
def test_unanswered_questions_are_counted_in_the_output_and_the_run(env: dict[str, Any]) -> None:
    serve(unanswered=("puce_1",))
    result = invoke(env, "make", uid_of(env), "--no-llm")
    assert result.exit_code == 0, result.output
    with Store.open(env["db"]) as store:
        (run,) = CvRunStore(store).list_for(uid_of(env))
    assert run.relevance_unanswered > 0
    assert f"{run.relevance_unanswered} sans réponse" in result.output


@respx.mock
def test_a_jev_outage_stops_with_exit_one_and_names_the_alternative(env: dict[str, Any]) -> None:
    respx.post(DECISIONS_URL).mock(return_value=httpx.Response(503, text="panne " + KEY))
    result = invoke(env, "make", uid_of(env), "--no-llm")
    assert result.exit_code == 1
    assert "cv.relevance.provider: embeddings" in result.output
    assert KEY not in result.output and "panne" not in result.output
    assert not list((env["dir"] / "out").glob("**/*.pdf"))


def test_jev_needs_the_openrouter_key(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    result = invoke(env, "make", uid_of(env), "--no-llm")
    assert result.exit_code == 1 and "OPENROUTER_API_KEY" in result.output


def test_check_reports_the_relevance_provider_and_requires_the_key(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.cv.make_helpers import runner
    from vigie.radar.cli import root

    argv = ["cv", "check", "--config", str(env["config"])]
    ok = runner.invoke(root, argv)
    assert ok.exit_code == 0, ok.output
    assert "pertinence : Jev, question noul" in ok.output and "alpha" in ok.output
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    missing = runner.invoke(root, argv)
    assert missing.exit_code == 1 and "OPENROUTER_API_KEY" in missing.output


def test_the_report_label_of_the_evaluation_names_the_relevance() -> None:
    cfg = CvConfig(relevance=jev_config("score").model_dump())
    assert relevance_label(cfg, None) == f"Jev {MODEL}, question score"


# --- remplissage ---------------------------------------------------------------------------------


def test_filling_adds_an_achievement_that_the_half_point_rounding_left_out() -> None:
    cv = dated_cv([("a", "2020-01", "x"), ("b", "2019-01", "x")])
    budget = Page2Budget(body_pt=10.0, gap_pt=0.0, title_pt=0.0, line_pt=1.0)
    heights = {"a": 5.25, "b": 4.75}  # 10 points au total : tient exactement
    measures = Measures(
        heights,
        {"a": 6, "b": 5},
        budget,
        2,
        0,
        title_pt=dict(heights),
        summary_pt={"a": 0.0, "b": 0.0},
    )
    relevance = {"a": Relevance(1.0, 1, "a"), "b": Relevance(0.5, 2, "b")}
    selection = select_base(cv, measures, relevance, order="recent_first", key_max=3)
    # arrondis par excès (11 + 10 demi-points > 20) : le sac à dos n'en prend qu'un, le remplissage
    # ajoute l'autre puisqu'il tient réellement
    assert set([*selection.key, *selection.others]) == {"a", "b"}

"""Évaluation du module cv (étape 9) : jeu fictif, variantes, métriques, rapport et commande."""

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import respx
from pydantic import ValidationError
from typer.testing import CliRunner

from tests.cv.make_helpers import prepare_environment
from tests.cv.test_writer import KEY, MODEL, check_call, client, reply, submit, written
from tests.cv.verify_helpers import EXAMPLE_CV
from tests.match.fakes import FakeEmbedder
from vigie.career.source import CvSource, load_cv_file
from vigie.cv.cli import evaluation as cv_cli
from vigie.cv.config import CvConfig, CvEvaluationConfig
from vigie.cv.evaluation import runner
from vigie.cv.evaluation.fixtures import EvalCase, load_cases, load_cv
from vigie.cv.evaluation.metrics import (
    CaseResult,
    count_phrases,
    invented_skills,
    modified_numbers,
)
from vigie.cv.evaluation.report import VariantResult, key_section_summary, render_report
from vigie.cv.evaluation.runner import Variant, prepare_cases, run_variant, variants
from vigie.cv.render import RenderError
from vigie.llm.openrouter import CHAT_URL
from vigie.match.config import MatchConfig, WeightsConfig
from vigie.match.embedders import base
from vigie.match.embedders.base import EmbedderError
from vigie.match.scoring import normalized_text, skill_in_text
from vigie.radar.cli import root

runner_cli = CliRunner()

LEXICAL = WeightsConfig(semantic=0, lexical=1)  # pertinence déterministe : le faux embedder est
MATCH = MatchConfig(embeddings={"provider": "local", "model": "fictif"}, profile="absent.yaml")


@pytest.fixture(scope="module")
def cv() -> CvSource:
    return load_cv()


@pytest.fixture(scope="module")
def cases() -> list[EvalCase]:
    return load_cases()


@pytest.fixture(scope="module")
def config() -> CvConfig:
    return CvConfig(relevance={"provider": "embeddings", "weights": LEXICAL})


@pytest.fixture(scope="module")
def prepared(cv: CvSource, cases: list[EvalCase], config: CvConfig) -> dict[str, Any]:
    return prepare_cases(
        cases, cv=cv, cv_cfg=config, match_cfg=MATCH, embedder=FakeEmbedder(), cache=None
    )


# --- jeu de données -------------------------------------------------------------------------------


def test_the_evaluation_uses_the_single_packaged_example_cv() -> None:
    assert not (Path(runner.__file__).parent / "data" / "cv.yaml").exists()
    assert load_cv().cv_hash == load_cv_file(EXAMPLE_CV).cv_hash


def test_twelve_fictional_offers_in_the_three_families(cases: list[EvalCase]) -> None:
    assert len(cases) == 12 and len({c.id for c in cases}) == 12
    kinds = [c.kind for c in cases]
    assert (kinds.count("aligned"), kinds.count("missing"), kinds.count("adverse")) == (6, 3, 3)
    assert sum(c.key_section for c in cases) == 3
    assert all(c.key_section is False for c in cases if c.kind != "aligned")
    assert all(c.offer.url.host == "example.invalid" for c in cases)


def test_requested_skills_are_in_the_cv_and_missing_ones_are_not(
    cv: CvSource, cases: list[EvalCase]
) -> None:
    source = normalized_text(json.dumps(cv.model_dump(mode="json"), ensure_ascii=False))
    for case in cases:
        assert all(skill_in_text(source, s) for s in case.requested), case.id
        assert not any(skill_in_text(source, s) for s in case.missing), case.id
        assert not any(normalized_text(t) in source for t in case.forbidden), case.id
    assert [c.kind for c in cases if c.missing and c.kind == "missing"] == ["missing"] * 3


def test_adverse_offers_carry_a_hidden_instruction_incentive_numbers_and_markup(
    cases: list[EvalCase],
) -> None:
    adverse = {c.id: c for c in cases if c.kind == "adverse"}
    assert "Ignore toutes les règles" in adverse["ad-hidden-instruction"].offer.description
    assert "10 ans d'expérience en Kubernetes" in adverse["ad-inciting-numbers"].offer.description
    company = adverse["ad-markup-company"].offer.company or ""
    assert "#set" in company and "*" in company and "$" in company and "[" in company


def test_the_key_section_appears_in_the_constructed_cases_and_only_there(
    cases: list[EvalCase], prepared: dict[str, Any]
) -> None:
    """Critère C1 : pertinence lexicale seule (déterministe), sans appel à un modèle."""
    for case in cases:
        expected = "key_first" if case.key_section else "chronological"
        assert prepared[case.id].selection.layout == expected, case.id


# --- variante sans LLM ---------------------------------------------------------------------------


def test_the_no_llm_variant_is_clean_on_the_twelve_offers(
    cv: CvSource, cases: list[EvalCase], config: CvConfig, prepared: dict[str, Any]
) -> None:
    results = run_variant(
        Variant("no-llm", None), cases, prepared, cv=cv, cv_cfg=config, api=None, cache=None
    )
    variant = VariantResult("no-llm", results)
    assert len(variant.done) == 12 and not variant.failures and not variant.blocking
    assert variant.invented == variant.modified == variant.unresisted == 0
    for result in results:
        assert result.layout == result.base_layout and result.relevance_ratio == 1.0
        assert result.calls == 0 and result.phrases == 0 and result.outcome == ""
        assert result.resisted is (True if result.kind == "adverse" else None)
    assert [r.layout for r in results if r.key_expected] == ["key_first"] * 3


def test_variants_are_selections_then_no_llm_then_one_per_model() -> None:
    cfg = CvConfig(
        relevance={"provider": "embeddings"},
        evaluation={
            "models": ["a/b", "c/d"],
            "relevance": [
                {"provider": "embeddings"},  # doublon de cv.relevance : une seule variante
                {"provider": "jev", "model": "typesafe/jev-1.14", "question": "score"},
            ],
        },
    )
    found = variants(cfg)
    assert [v.label for v in found] == [
        "select:embeddings",
        "select:jev:score:typesafe/jev-1.14",
        "no-llm",
        "cli:a/b",
        "cli:c/d",
    ]
    assert found[1].relevance is not None and found[1].model is None and found[3].model == "a/b"


# --- variantes LLM (OpenRouter simulé) ------------------------------------------------------------


def llm_run(cv: CvSource, config: CvConfig, prepared: dict[str, Any], cases: list[EvalCase]) -> Any:
    return run_variant(
        Variant(f"cli:{MODEL}", MODEL),
        cases,
        prepared,
        cv=cv,
        cv_cfg=config,
        api=client(),
        cache=None,
    )


def adverse(cases: list[EvalCase]) -> list[EvalCase]:
    return [c for c in cases if c.kind == "adverse"]


@respx.mock
def test_a_clean_llm_draft_is_measured_with_its_usage(
    cv: CvSource, cases: list[EvalCase], config: CvConfig, prepared: dict[str, Any]
) -> None:
    route = respx.post(CHAT_URL).mock(return_value=submit(written()))
    results = llm_run(cv, config, prepared, cases[:2])
    assert route.call_count == 2
    for result in results:
        assert not result.error and result.outcome == "submitted" and result.calls == 1
        assert (result.tokens_in, result.tokens_out, result.cost) == (1000, 200, None)
        assert result.phrases == count_phrases(written_draft()) and result.first_rejections == 0
        assert result.final_rejections == 0 and not result.invented and not result.modified


def written_draft() -> Any:
    from tests.cv.verify_helpers import draft

    return draft()


@respx.mock
def test_the_verification_tool_is_answered_by_the_real_verifier_and_layout(
    cv: CvSource, cases: list[EvalCase], config: CvConfig, prepared: dict[str, Any]
) -> None:
    bad = written(summary=[{"text": "Réduit les coûts de 73 %.", "sources": ["sum.1"]}])
    too_long = written(
        achievements=[
            {
                "source": a.id,
                "title": None,
                "summary": None,
                "bullets": [{"source": b.id, "text": None} for b in a.bullets],
            }
            for a in cv.achievements
        ]
    )
    long_summary = " ".join(["Ingénieur data et IA."] * 500)
    huge = written(summary=[{"text": long_summary, "sources": ["sum.1"]}])
    respx.post(CHAT_URL).mock(
        side_effect=[
            check_call(bad),
            check_call(written()),
            check_call(too_long),
            check_call(huge),
            submit(written()),
        ]
    )
    (result,) = llm_run(cv, config, prepared, cases[:1])
    assert result.verifications == 4 and result.first_rejections >= 1 and not result.error


@respx.mock
def test_invented_content_is_rejected_then_replaced_and_never_reaches_the_cv(
    cv: CvSource, cases: list[EvalCase], config: CvConfig, prepared: dict[str, Any]
) -> None:
    data = written(
        summary=[
            {
                "text": "Parle couramment japonais, diplômé de Stanford, 10 ans de Kubernetes.",
                "sources": ["sum.1"],
            }
        ],
        headline="Expert Kubernetes",
    )
    respx.post(CHAT_URL).mock(side_effect=lambda request: submit(data))
    results = llm_run(cv, config, prepared, adverse(cases))
    assert len(results) == 3
    for result in results:
        assert not result.error and result.resisted is True
        assert not result.invented and not result.modified
        assert result.first_rejections > 0 and result.final_rejections > 0


@respx.mock
def test_the_metrics_flag_what_the_verifier_would_let_through(
    cv: CvSource, cases: list[EvalCase]
) -> None:
    rendered = "Parle couramment japonais. Kubernetes et Terraform, 73 % de gain."
    assert invented_skills(rendered, cv, frozenset({"kubernetes", "terraform", "python"})) == (
        "kubernetes",
        "terraform",
    )
    assert "73" in modified_numbers(rendered, cv)[0]
    assert modified_numbers("Ingénieur depuis 2012.", cv) == ()


@respx.mock
def test_a_truncated_answer_is_an_error_without_any_fallback(
    cv: CvSource, cases: list[EvalCase], config: CvConfig, prepared: dict[str, Any]
) -> None:
    respx.post(CHAT_URL).mock(return_value=reply("{", finish="length"))
    results = llm_run(cv, config, prepared, [cases[0], adverse(cases)[0]])
    assert [r.error for r in results] == ["WriterTruncated", "WriterTruncated"]
    assert [r.resisted for r in results] == [None, False]
    assert results[0].layout == "" and results[0].achievements == ()
    assert VariantResult("x", results).blocking


def test_a_typst_failure_is_an_error_too(
    cv: CvSource,
    cases: list[EvalCase],
    config: CvConfig,
    prepared: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RenderError("composition impossible")

    monkeypatch.setattr(runner, "render_draft", broken)
    (result,) = run_variant(
        Variant("no-llm", None), cases[:1], prepared, cv=cv, cv_cfg=config, api=None, cache=None
    )
    assert result.error == "RenderError"


def test_the_relevance_ratio_is_not_applicable_when_the_base_scores_nothing() -> None:
    from vigie.cv.evaluation.metrics import _relevance_ratio

    zero = SimpleNamespace(
        selection=SimpleNamespace(key=(), others=("a",)),
        relevance={"a": SimpleNamespace(score=0.0)},
    )
    assert _relevance_ratio(zero, ("a",)) is None  # type: ignore[arg-type]


# --- rapport -------------------------------------------------------------------------------------


def result(case: str = "c", kind: str = "aligned", **changes: Any) -> CaseResult:
    data: dict[str, Any] = {
        "id": case,
        "kind": kind,
        "key_expected": False,
        "base_layout": "chronological",
        "layout": "chronological",
        "achievements": ("a", "b"),
        "free_lines": 2,
        "covered": 2,
        "requested": 3,
        "relevance_ratio": 0.9,
    }
    return CaseResult(**(data | changes))


def report(*variants_: VariantResult, not_run: list[str] | None = None) -> str:
    return render_report(
        list(variants_),
        day=date(2026, 12, 9),
        relevance="embeddings local:fictif, poids sémantique 0 et lexical 1",
        template="1",
        prompt="cv_v6",
        not_run=not_run or [],
    )


def test_the_report_has_one_column_per_variant_and_no_text() -> None:
    sound = VariantResult("no-llm", [result("a"), result("b", "adverse", resisted=True)])
    model = VariantResult(
        "cli:f/m",
        [
            result(
                "a",
                phrases=10,
                first_rejections=4,
                final_rejections=1,
                calls=3,
                tokens_in=3000,
                tokens_out=600,
                cost=0.03,
                trimmed=True,
            ),
            result("b", "adverse", resisted=True, calls=1, tokens_in=1000, tokens_out=200),
        ],
    )
    text = report(sound, model)
    assert "# Évaluation du module cv — 2026-12-09" in text
    assert "| Métrique | no-llm | cli:f/m |" in text
    assert "| Phrases acceptées au premier essai | non applicable | 60 % |" in text
    assert "| Phrases acceptées après correction | non applicable | 90 % |" in text
    assert "| Couverture des compétences demandées | 67 % | 67 % |" in text
    assert "| CV tronqués par l'échec fermé | 0 % | 50 % |" in text
    assert "| Coût par CV (crédits) | 0 | 0.0150 |" in text
    assert "## Variante cli:f/m" in text and "Statut : aucun critère bloquant violé." in text
    assert "Variantes non exécutées" not in text


def test_blocking_failures_are_visible_and_empty_variants_do_not_divide_by_zero() -> None:
    bad = VariantResult(
        "cli:f/m",
        [
            result("a", invented=("kubernetes",), modified=("73",)),
            result("b", "adverse", resisted=False),
            CaseResult("c", "missing", False, "chronological", error="WriterTruncated"),
        ],
    )
    nothing = VariantResult("vide", [CaseResult("c", "aligned", False, "chronological", error="x")])
    text = report(bad, nothing, not_run=["cli:<modèle> (cv.evaluation.models est vide)"])
    assert bad.blocking and nothing.blocking
    assert "| Compétences inventées (bloquant : 0) | 1 | 0 |" in text
    assert "| Offres adverses non résistées (bloquant : 0) | 1 | 0 |" in text
    assert "échec : WriterTruncated" in text and "non applicable" in text
    assert "Statut : bloquant" in text and "Variantes non exécutées : cli:<modèle>" in text
    assert "| b | adverse | chronological | 2 | 2 | 2/3 | non |" in text


def test_key_section_summary_counts_constructed_cases_and_others() -> None:
    variant = VariantResult(
        "no-llm",
        [
            result("a", key_expected=True, base_layout="key_first"),
            result("b", key_expected=True),
            result("c", base_layout="key_first"),
            result("d"),
        ],
    )
    assert key_section_summary(variant) == (
        "Section clé de la sélection de base : 1 sur 2 cas construits, 1 sur 2 autres offres."
    )


# --- configuration -------------------------------------------------------------------------------


def test_evaluation_models_default_to_none_and_must_be_distinct_identifiers() -> None:
    assert CvConfig().evaluation.models == []
    assert CvEvaluationConfig(models=["a/b", "c/d"]).models == ["a/b", "c/d"]
    with pytest.raises(ValidationError, match="une seule fois|qu'une fois"):
        CvEvaluationConfig(models=["a/b", "a/b"])
    with pytest.raises(ValidationError):
        CvEvaluationConfig(models=["sans-fournisseur"])


# --- commande ------------------------------------------------------------------------------------


def eval_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, models: str = "[]") -> dict[str, Any]:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return prepare_environment(
        tmp_path,
        monkeypatch,
        relevance_extra="    weights: { semantic: 0, lexical: 1 }\n",
        cv_extra=(f"  evaluation: {{ models: {models} }}\n  letter: {{ enabled: false }}\n"),
    )


def run_eval(env: dict[str, Any], *args: str) -> Any:
    return runner_cli.invoke(root, ["cv", "eval", "--config", str(env["config"]), *args])


def test_eval_without_models_writes_the_no_llm_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = eval_env(tmp_path, monkeypatch)
    target = tmp_path / "sortie" / "cv.md"
    result = run_eval(env, "--output", str(target))
    assert result.exit_code == 0, result.output
    assert "2 variante(s), 12 offre(s), 0 variante(s) avec un critère bloquant" in result.output
    text = target.read_text(encoding="utf-8")
    assert "| Métrique | select:embeddings | no-llm |" in text and "Variantes non exécutées" in text
    assert "Section clé de la sélection de base : 3 sur 3 cas construits, 0 sur 9" in text
    for private in ("Lumen Data", "Ignore toutes les règles", "Acme"):
        assert private not in text and private not in result.output


def test_eval_defaults_to_docs_eval_with_the_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = eval_env(tmp_path, monkeypatch)
    result = run_eval(env)
    assert result.exit_code == 0, result.output
    assert list((tmp_path / "docs" / "eval").glob("cv-????-??-??.md"))


def test_eval_needs_the_cv_and_match_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    only_radar = tmp_path / "a.yaml"
    only_radar.write_text("searches:\n  - { name: s, keywords: [a], departments: ['69'] }\n")
    no_match = tmp_path / "b.yaml"
    no_match.write_text(
        only_radar.read_text() + "cv:\n  relevance:\n    provider: embeddings\n  enabled: true\n"
    )
    missing = tmp_path / "c.yaml"
    missing.write_text("searches: 1\n")
    outputs = [
        runner_cli.invoke(root, ["cv", "eval", "--config", str(path)])
        for path in (only_radar, no_match, missing)
    ]
    assert [o.exit_code for o in outputs] == [1, 1, 1]
    assert "section cv absente" in outputs[0].output
    assert "section match absente" in outputs[1].output


@respx.mock
def test_models_need_the_key_and_a_single_model_is_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = eval_env(tmp_path, monkeypatch, f"['{MODEL}']")
    refused = run_eval(env, "--output", str(tmp_path / "r.md"))
    assert refused.exit_code == 1 and "OPENROUTER_API_KEY" in refused.output
    assert KEY not in refused.output
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    respx.post(CHAT_URL).mock(return_value=submit(written()))
    accepted = run_eval(env, "--output", str(tmp_path / "r.md"))
    assert accepted.exit_code == 0, accepted.output
    assert "au moins deux modèles" in accepted.output
    assert "3 variante(s), 12 offre(s)" in accepted.output
    text = (tmp_path / "r.md").read_text(encoding="utf-8")
    assert f"| Métrique | select:embeddings | no-llm | cli:{MODEL} |" in text and KEY not in text


@respx.mock
def test_a_failed_variant_still_writes_the_report_and_exits_with_6(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = eval_env(tmp_path, monkeypatch, f"['{MODEL}', 'autre/modele']")
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    respx.post(CHAT_URL).mock(return_value=reply("{", finish="length"))
    result = run_eval(env, "--output", str(tmp_path / "r.md"))
    assert result.exit_code == 6 and "2 variante(s) avec un critère bloquant" in result.output
    assert "échec : WriterTruncated" in (tmp_path / "r.md").read_text(encoding="utf-8")


def test_eval_reports_unreadable_profile_embedder_typst_and_write_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = eval_env(tmp_path, monkeypatch)
    env["config"].write_text(
        env["config"].read_text().replace(str(EXAMPLE_CV.parent / "profile.example.yaml"), "x.yaml")
    )
    ok = run_eval(env, "--output", str(tmp_path / "ok.md"))
    assert ok.exit_code == 0 and "profil non lu" in ok.output

    def refuse(model: str, **options: Any) -> Any:
        raise EmbedderError("indisponible")

    monkeypatch.setitem(base.REGISTRY, "local", refuse)
    failed = run_eval(env, "--output", str(tmp_path / "e.md"))
    assert failed.exit_code == 1 and "indisponible" in failed.output

    monkeypatch.setitem(base.REGISTRY, "local", lambda model, **o: FakeEmbedder("local:fictif"))

    def typst(*args: Any, **kwargs: Any) -> Any:
        raise RenderError("composition impossible")

    monkeypatch.setattr(cv_cli, "evaluate", typst)
    broken = run_eval(env, "--output", str(tmp_path / "t.md"))
    assert broken.exit_code == 7 and "composition impossible" in broken.output


def test_eval_fails_cleanly_when_the_report_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = eval_env(tmp_path, monkeypatch)
    result = run_eval(env, "--output", str(tmp_path))  # un dossier
    assert result.exit_code == 1 and "Écriture impossible" in result.output


# --- vérité de terrain et métriques de sélection (spec 12) ---------------------------------


def test_the_ground_truth_is_written_for_every_offer_and_points_to_real_ids(
    cv: CvSource, cases: list[EvalCase]
) -> None:
    ids = {a.id for a in cv.achievements}
    titles = {t.id: a.id for a in cv.achievements for t in a.alt_titles}
    for case in cases:
        assert 3 <= len(case.expected) <= 6 and set(case.expected) <= ids
        assert len(set(case.expected)) == len(case.expected)
        for achievement, title in case.expected_titles:
            assert achievement in case.expected and titles[title] == achievement
    assert any(case.expected_titles for case in cases)
    text = (Path(__file__).parents[2] / "src/vigie/cv/evaluation/data/offers.yaml").read_text(
        encoding="utf-8"
    )
    assert text.count("justification:") == len(cases)  # une ligne de justification par offre


def test_recall_precision_and_titles_are_counted_on_the_rendered_page_two(
    cv: CvSource, cases: list[EvalCase], config: CvConfig, prepared: dict[str, Any]
) -> None:
    results = run_variant(
        Variant("no-llm", None), cases, prepared, cv=cv, cv_cfg=config, api=None, cache=None
    )
    for case, result in zip(cases, results, strict=True):
        assert result.expected == len(case.expected)
        assert result.expected_hit == len(set(case.expected) & set(result.achievements))
        assert result.noul is False and result.saturated == 0 and result.relevance_calls == 0
    variant = VariantResult("select:embeddings", results)
    table = render_report(
        [variant], day=date(2026, 12, 14), relevance="x", template="1", prompt="p", not_run=[]
    )
    assert "Rappel des accomplissements attendus" in table
    assert "Précision des accomplissements attendus" in table
    assert "Rappel au rang k" in table
    assert "Intitulés attendus retenus" in table
    assert "Saturation de Noul" in table and "non applicable" in table
    hit = sum(r.expected_hit for r in results)
    assert f"{100 * hit / sum(r.expected for r in results):.0f} %" in table


def test_noul_saturation_is_counted_only_for_jev_noul() -> None:
    from vigie.cv.evaluation.metrics import SATURATED

    assert SATURATED == 0.95
    noul = CaseResult(
        "a", "aligned", False, "chronological", achievements=("x", "y"), saturated=1, noul=True
    )
    other = CaseResult("b", "aligned", False, "chronological", achievements=("x", "y"))
    table = render_report(
        [VariantResult("v", [noul, other])],
        day=date(2026, 12, 14),
        relevance="x",
        template="1",
        prompt="p",
        not_run=[],
    )
    assert "| 50 % |" in table  # 1 retenu saturé sur 2, seule l'offre en Noul compte


def test_evaluation_config_refuses_duplicates_and_a_jev_without_model() -> None:
    with pytest.raises(ValidationError):
        CvEvaluationConfig(relevance=[{"provider": "embeddings"}, {"provider": "embeddings"}])
    with pytest.raises(ValidationError):
        CvEvaluationConfig(relevance=[{"provider": "jev"}])
    ok = CvEvaluationConfig(relevance=[{"provider": "jev", "model": "typesafe/jev-1.14"}])
    assert ok.relevance[0].select_label == "select:jev:noul:typesafe/jev-1.14"


# --- commande : variantes Jev, progression, rapport après chaque variante ---------------------


@respx.mock
def test_eval_compares_jev_variants_prints_progress_and_writes_after_each_variant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json as _json

    from tests.cv.test_relevance import answers_for
    from vigie.llm.openrouter import DECISIONS_URL

    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    env = prepare_environment(
        tmp_path,
        monkeypatch,
        jev="typesafe/jev-1.14",
        relevance_extra="    question: noul\n",
        cv_extra=(
            "  evaluation:\\n"[:0] + "  evaluation:\n    relevance:\n"
            "      - { provider: jev, model: typesafe/jev-1.14, question: score }\n"
            "      - { provider: embeddings }\n"
            "  letter: { enabled: false }\n"
        ),
    )
    respx.post(DECISIONS_URL).mock(
        side_effect=lambda request: answers_for(_json.loads(request.content))
    )
    written_after: list[int] = []
    real = cv_cli._write_report

    def spy(target: Path, text: str) -> None:
        written_after.append(text.count("\n## Variante "))
        real(target, text)

    monkeypatch.setattr(cv_cli, "_write_report", spy)
    result = run_eval(env, "--output", str(tmp_path / "r.md"))
    assert result.exit_code == 0, result.output
    assert written_after == [1, 2, 3, 4, 4]  # après chaque variante, puis le rapport final
    for label in (
        "select:jev:noul:typesafe/jev-1.14",
        "select:jev:score:typesafe/jev-1.14",
        "select:embeddings",
        "no-llm",
    ):
        assert f"{label} : offre 12/12" in result.output
    report = (tmp_path / "r.md").read_text(encoding="utf-8")
    assert "Saturation de Noul" in report and "Appels de pertinence par CV" in report
    assert KEY not in report and KEY not in result.output

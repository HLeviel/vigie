"""Embeddings OpenRouter : requête, réponse, erreurs, confidentialité, configuration."""

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr, ValidationError

from tests.match.cli_helpers import SEARCHES, invoke, runner
from tests.match.fakes import FakeEmbedder
from tests.match.helpers import PROFILE_EXAMPLE
from tests.match.llm_helpers import KEY
from vigie.match.config import MatchConfig
from vigie.match.embedders import base
from vigie.match.embedders.base import EmbedderError, build_embedder
from vigie.match.embedders.cache import BATCH_SIZE
from vigie.match.embedders.openrouter import MAX_TEXTS, URL, OpenRouterEmbedder
from vigie.radar.cli import root
from vigie.radar.config import ConfigError, load_config_text
from vigie.radar.http import SourceHttpClient

MODEL = "fournisseur-fictif/embed-un"
DIM = 8


def embedder(dim: int = DIM, model: str = MODEL) -> OpenRouterEmbedder:
    client = SourceHttpClient("openrouter", min_interval=0, sleep=lambda _s: None)
    return OpenRouterEmbedder(model, SecretStr(KEY), dimensions=dim, client=client)


def answer(count: int, dim: int = DIM, order: list[int] | None = None) -> dict[str, Any]:
    indices = order if order is not None else list(range(count))
    return {
        "object": "list",
        "id": "emb-test",
        "model": MODEL,
        "data": [
            {"object": "embedding", "index": i, "embedding": [float(i + 1)] + [0.5] * (dim - 1)}
            for i in indices
        ],
        "usage": {"prompt_tokens": 12, "total_tokens": 12},
    }


def ok(count: int, **kw: Any) -> httpx.Response:
    return httpx.Response(200, json=answer(count, **kw))


# --- requête --------------------------------------------------------------------------------------


@respx.mock
def test_request_follows_the_documented_embeddings_format() -> None:
    route = respx.post(URL).mock(return_value=ok(3))
    vectors = embedder().embed(["a", "b", "c"], "query")
    assert len(vectors) == 3 and all(len(v) == DIM for v in vectors)
    request = route.calls.last.request
    assert str(request.url) == "https://openrouter.ai/api/v1/embeddings"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {
        "model": MODEL,  # lu de la configuration, jamais du code
        "input": ["a", "b", "c"],
        "dimensions": DIM,
        "encoding_format": "float",
        "input_type": "search_query",
        "provider": {"data_collection": "deny"},
    }


@respx.mock
@pytest.mark.parametrize(
    ("kind", "expected"), [("query", "search_query"), ("document", "search_document")]
)
def test_input_type_depends_on_kind(kind: str, expected: str) -> None:
    route = respx.post(URL).mock(return_value=ok(1))
    embedder().embed(["a"], kind)  # type: ignore[arg-type]
    assert json.loads(route.calls.last.request.content)["input_type"] == expected


@respx.mock
def test_data_collection_is_denied_and_require_parameters_is_not_sent() -> None:
    """`require_parameters` exclurait tous les fournisseurs d'un modèle sans paramètre annoncé."""
    route = respx.post(URL).mock(return_value=ok(1))
    embedder().embed(["a"], "document")
    provider = json.loads(route.calls.last.request.content)["provider"]
    assert provider == {"data_collection": "deny"}


@respx.mock
def test_large_batches_are_split() -> None:
    route = respx.post(URL).mock(side_effect=lambda req: ok(len(json.loads(req.content)["input"])))
    texts = [f"t{n}" for n in range(MAX_TEXTS + 5)]
    vectors = embedder().embed(texts, "document")
    assert len(vectors) == len(texts) and MAX_TEXTS == BATCH_SIZE == 64
    assert [len(json.loads(c.request.content)["input"]) for c in route.calls] == [MAX_TEXTS, 5]


# --- réponse --------------------------------------------------------------------------------------


@respx.mock
def test_vectors_are_put_back_in_input_order_by_index() -> None:
    respx.post(URL).mock(return_value=ok(3, order=[2, 0, 1]))
    vectors = embedder().embed(["a", "b", "c"], "document")
    assert [v[0] for v in vectors] == [
        1.0,
        2.0,
        3.0,
    ]  # l'index 0 d'abord, quel que soit l'ordre reçu


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"data": None},
        {"data": "abc"},
        {"data": []},
        {"data": [{"index": 0, "embedding": [0.1] * DIM}]},  # un vecteur pour deux textes
        {"data": [{"index": 0, "embedding": "AAAA"}, {"index": 1, "embedding": "AAAA"}]},  # base64
        {"data": [{"index": 0, "embedding": [0.1] * DIM}] * 2},  # index en double
        {"data": [{"index": 0, "embedding": [0.1] * DIM}, {"index": 5, "embedding": [0.1] * DIM}]},
        {"data": [{"index": -1, "embedding": [0.1] * DIM}, {"index": 0, "embedding": [0.1] * DIM}]},
        {
            "data": [
                {"index": True, "embedding": [0.1] * DIM},
                {"index": 0, "embedding": [0.1] * DIM},
            ]
        },
        {"data": [{"embedding": [0.1] * DIM}, {"embedding": [0.1] * DIM}]},  # sans index
        {"data": [{"index": 0, "embedding": ["x"] * DIM}, {"index": 1, "embedding": [0.1] * DIM}]},
        [1, 2],
    ],
)
@respx.mock
def test_anything_but_the_documented_shape_is_refused(payload: Any) -> None:
    respx.post(URL).mock(return_value=httpx.Response(200, json=payload))
    with pytest.raises(EmbedderError):
        embedder().embed(["a", "b"], "document")


@respx.mock
def test_wrong_dimension_is_refused_with_a_fixed_message() -> None:
    respx.post(URL).mock(return_value=ok(2, dim=DIM + 1))
    with pytest.raises(EmbedderError) as exc:
        embedder().embed(["secret-a", "secret-b"], "document")
    assert "dimension" in str(exc.value) and "secret-a" not in str(exc.value)


@respx.mock
def test_non_json_body_is_refused() -> None:
    respx.post(URL).mock(return_value=httpx.Response(200, text="<html>pas du json</html>"))
    with pytest.raises(EmbedderError):
        embedder().embed(["a"], "document")


# --- erreurs --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "OPENROUTER_API_KEY"),
        (403, "OPENROUTER_API_KEY"),
        (402, "crédits insuffisants"),
        (429, "limite de débit"),
        (400, "dimensions"),
        (404, "input_type"),
        (503, "provider.data_collection=deny"),
    ],
)
@respx.mock
def test_http_errors_give_a_clear_message_without_server_text_or_input(
    status: int, expected: str
) -> None:
    leak = "TEXTE-CONFIDENTIEL-DU-PROFIL"
    respx.post(URL).mock(
        return_value=httpx.Response(status, json={"error": {"code": status, "message": leak}})
    )
    with pytest.raises(EmbedderError) as exc:
        embedder().embed([leak], "document")
    text = str(exc.value)
    assert expected in text and str(status) in text
    assert leak not in text and KEY not in text


@respx.mock
def test_network_error_is_generic() -> None:
    respx.post(URL).mock(side_effect=httpx.ConnectError("hôte-secret.example"))
    with pytest.raises(EmbedderError) as exc:
        embedder().embed(["a"], "document")
    assert "injoignable" in str(exc.value) and "hôte-secret" not in str(exc.value)


@respx.mock
def test_transient_errors_are_retried_by_the_common_client() -> None:
    route = respx.post(URL).mock(side_effect=[httpx.Response(429), httpx.Response(503), ok(1)])
    assert len(embedder().embed(["a"], "document")) == 1 and route.call_count == 3


@respx.mock
def test_the_api_key_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    respx.post(URL).mock(return_value=ok(1))
    emb = embedder()
    emb.embed(["a"], "document")
    respx.post(URL).mock(return_value=httpx.Response(401))
    with pytest.raises(EmbedderError) as exc:
        emb.embed(["a"], "document")
    assert KEY not in caplog.text and KEY not in str(exc.value)
    assert KEY not in repr(vars(emb)) and KEY not in repr(emb.name)


# --- fabrique, registre ---------------------------------------------------------------------------


def test_name_includes_the_model_and_the_dimension() -> None:
    assert embedder(1536).name == f"openrouter:{MODEL}@1536"
    assert embedder(1024).name != embedder(1536).name  # changer de dimension réencode
    assert embedder(dim=4).dim == 4


def test_zero_dimension_is_refused() -> None:
    with pytest.raises(EmbedderError):
        embedder(0)


def test_build_embedder_reads_the_key_from_settings_and_requires_dimensions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # pas de .env
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    built = build_embedder("openrouter", MODEL, dimensions=1536)
    assert isinstance(built, OpenRouterEmbedder) and built.name == f"openrouter:{MODEL}@1536"
    with pytest.raises(EmbedderError) as exc:
        build_embedder("openrouter", MODEL)
    assert "dimensions" in str(exc.value)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(EmbedderError) as exc:
        build_embedder("openrouter", MODEL, dimensions=1536)
    assert "OPENROUTER_API_KEY" in str(exc.value)
    monkeypatch.setenv("OPENROUTER_API_KEY", "   ")  # secret vide : absent
    with pytest.raises(EmbedderError):
        build_embedder("openrouter", MODEL, dimensions=1536)


def test_no_vendor_model_identifier_is_written_in_the_code() -> None:
    import re

    src = Path(__file__).parents[2] / "src" / "vigie"
    vendor = re.compile(r"\b(cohere|mistralai|openai|anthropic|google)/[a-z0-9]", re.IGNORECASE)
    assert [p.name for p in src.rglob("*.py") if vendor.search(p.read_text("utf-8"))] == []


# --- configuration --------------------------------------------------------------------------------


def parse(embeddings: str) -> Any:
    return load_config_text(SEARCHES + f"match: {{ embeddings: {embeddings} }}\n").match.embeddings  # type: ignore[union-attr]


def test_openrouter_embeddings_config() -> None:
    entry = parse(f"{{ provider: openrouter, model: {MODEL}, dimensions: 1536 }}")
    assert entry.dimensions == 1536 and entry.embedder_name == f"openrouter:{MODEL}@1536"
    assert entry.options() == {"dimensions": 1536}


@pytest.mark.parametrize(
    "embeddings",
    [
        f"{{ provider: openrouter, model: {MODEL} }}",  # dimension obligatoire
        "{ provider: openrouter, model: sans-fournisseur, dimensions: 1536 }",
        f"{{ provider: openrouter, model: {MODEL}, dimensions: 0 }}",
        f"{{ provider: openrouter, model: {MODEL}, dimensions: -3 }}",
        f"{{ provider: openrouter, model: {MODEL}, dimensions: 9000 }}",
        f"{{ provider: openrouter, model: {MODEL}, dimensions: 1536, region: us-west-1 }}",
        "{ provider: bedrock, model: m, dimensions: 768 }",
        "{ provider: local, model: m, dimensions: 1024 }",
        "{ provider: autre, model: m }",
    ],
)
def test_invalid_embeddings_configs_are_refused(embeddings: str) -> None:
    with pytest.raises(ConfigError):
        load_config_text(SEARCHES + f"match: {{ embeddings: {embeddings} }}\n")


def test_other_providers_keep_their_names_and_rules() -> None:
    assert parse("{ provider: bedrock, model: m }").embedder_name == "bedrock:m@1536"
    assert (
        parse("{ provider: bedrock, model: m, dimensions: 1024 }").embedder_name == "bedrock:m@1024"
    )
    assert parse("{ provider: local, model: m }").embedder_name == "local:m"
    assert MatchConfig.model_validate({"embeddings": {"provider": "local", "model": "m"}})
    with pytest.raises(ValidationError):
        MatchConfig.model_validate({"embeddings": {"provider": "openrouter", "model": MODEL}})


# --- `vigie match check` --------------------------------------------------------------------------


def check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str | None) -> Any:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    if key is not None:
        monkeypatch.setenv("OPENROUTER_API_KEY", key)
    profile = tmp_path / "profile.yaml"
    profile.write_text(PROFILE_EXAMPLE.read_text())
    config = tmp_path / "radar.yaml"
    config.write_text(
        SEARCHES + f"match:\n  profile: {profile}\n"
        f"  embeddings: {{ provider: openrouter, model: {MODEL}, dimensions: 1536 }}\n"
    )
    return runner.invoke(root, ["match", "check", "--config", str(config)])


def test_check_requires_the_key_and_prints_no_secret_or_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = check(tmp_path, monkeypatch, None)
    assert missing.exit_code == 1 and "OPENROUTER_API_KEY" in missing.output
    ok_ = check(tmp_path, monkeypatch, "sk-or-valeur-secrete")
    assert ok_.exit_code == 0, ok_.output
    assert "dimension 1536" in ok_.output and "aucun appel réseau" in ok_.output
    assert "sk-or-valeur-secrete" not in ok_.output and MODEL not in ok_.output
    blank = check(tmp_path, monkeypatch, "  ")
    assert blank.exit_code == 1


# --- évaluation : comparer Bedrock et OpenRouter --------------------------------------------------


def test_eval_compares_a_bedrock_model_and_an_openrouter_model(
    setup: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Candidats de nature différente dans une même évaluation (deux noms, deux variantes)."""
    from tests.match.test_label_eval_cli import label_fixture

    seen: list[tuple[str, dict[str, object]]] = []

    def factory(provider: str):  # type: ignore[no-untyped-def]
        def build(model: str, **options: object) -> FakeEmbedder:
            seen.append((provider, {"model": model, **options}))
            return FakeEmbedder(name=f"{provider}:{model}@{options.get('dimensions', 1536)}")

        return build

    monkeypatch.setitem(base.REGISTRY, "bedrock", factory("bedrock"))
    monkeypatch.setitem(base.REGISTRY, "openrouter", factory("openrouter"))
    setup["config"].write_text(
        SEARCHES + f"match:\n  enabled: true\n  profile: {setup['profile']}\n"
        "  embeddings: { provider: bedrock, model: us.cohere.embed-v4:0, region: us-west-1 }\n"
        "  evaluation:\n    candidates:\n"
        f"      - {{ provider: openrouter, model: {MODEL}, dimensions: 1536 }}\n"
    )
    label_fixture(setup)
    out = setup["tmp"] / "r.md"
    result = invoke(setup, "eval", "--output", str(out))
    assert result.exit_code == 0, result.output
    assert [p for p, _ in seen] == ["bedrock", "openrouter"]
    assert seen[1][1] == {"model": MODEL, "dimensions": 1536}
    report = out.read_text()
    assert "`emb:bedrock:us.cohere.embed-v4:0@1536`" in report
    assert f"`emb:openrouter:{MODEL}@1536`" in report
    assert "Offres plongées" in report and MODEL in report


def test_run_match_names_the_openrouter_embedder_without_building_it(tmp_path: Path) -> None:
    from vigie.match.runner import key_for

    profile = tmp_path / "profile.yaml"
    profile.write_text(PROFILE_EXAMPLE.read_text())
    cfg = load_config_text(
        SEARCHES + f"match:\n  profile: {profile}\n"
        f"  embeddings: {{ provider: openrouter, model: {MODEL}, dimensions: 1024 }}\n"
    ).match
    assert cfg is not None and key_for(cfg).model == f"openrouter:{MODEL}@1024"

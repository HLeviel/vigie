import io
import json
from typing import Any

import pytest
from botocore.exceptions import BotoCoreError, ClientError

from vigie.match.embedders import base
from vigie.match.embedders.base import EmbedderError, build_embedder
from vigie.match.embedders.bedrock import (
    ACCEPTED_FORMS,
    MAX_TEXTS,
    BedrockEmbedder,
    is_supported_model,
)
from vigie.match.embedders.local import LocalEmbedder, load_sentence_transformer

MODEL = "cohere.embed-v4"


# --- registre -------------------------------------------------------------------------------------


def test_both_providers_are_registered() -> None:
    import vigie.match.embedders  # noqa: F401

    assert {"local", "bedrock"} <= set(base.REGISTRY)


def test_build_embedder_uses_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeBedrock()
    monkeypatch.setitem(base.REGISTRY, "bedrock", lambda model: BedrockEmbedder(model, client))
    assert build_embedder("bedrock", MODEL).name == f"bedrock:{MODEL}@1536"


# --- local ----------------------------------------------------------------------------------------


class FakeModel:
    def __init__(self, dim: int = 3) -> None:
        self.dim = dim
        self.max_seq_length: Any = 512
        self.seen: list[list[str]] = []
        self.options: dict[str, Any] = {}

    def get_sentence_embedding_dimension(self) -> int:
        return self.dim

    def encode(self, texts: list[str], **options: Any) -> list[list[float]]:
        self.seen.append(texts)
        self.options = options
        return [[float(len(t)), 1.0, 0.0][: self.dim] + [0.0] * (self.dim - 3) for t in texts]


def test_local_embedder_loads_the_model_and_exposes_name_and_dim() -> None:
    loaded: list[str] = []

    def loader(model: str) -> FakeModel:
        loaded.append(model)
        return FakeModel(dim=4)

    embedder = LocalEmbedder("un/modele", loader)
    assert loaded == ["un/modele"]
    assert (embedder.name, embedder.dim) == ("local:un/modele", 4)


def test_local_embed_returns_plain_float_lists_without_progress_bar() -> None:
    model = FakeModel()
    embedder = LocalEmbedder("un/modele", lambda _m: model)
    vectors = embedder.embed(["ab", "cde"], "document")
    assert vectors == [[2.0, 1.0, 0.0], [3.0, 1.0, 0.0]]
    assert model.seen == [["ab", "cde"]]  # aucun préfixe hors famille E5
    assert model.options == {"normalize_embeddings": True, "show_progress_bar": False}


def test_local_e5_models_get_query_and_passage_prefixes() -> None:
    model = FakeModel()
    embedder = LocalEmbedder("intfloat/multilingual-e5-small", lambda _m: model)
    embedder.embed(["profil"], "query")
    embedder.embed(["offre"], "document")
    assert model.seen == [["query: profil"], ["passage: offre"]]


def test_local_rejects_an_unknown_dimension() -> None:
    class NoDim(FakeModel):
        def get_sentence_embedding_dimension(self) -> int:
            return None  # type: ignore[return-value]

    with pytest.raises(EmbedderError):
        LocalEmbedder("m", lambda _m: NoDim())


@pytest.mark.parametrize("limit", [None, 0, -1, True, "512"])
def test_local_refuses_a_model_without_a_known_length_limit(limit: Any) -> None:
    model = FakeModel()
    model.max_seq_length = limit
    with pytest.raises(EmbedderError, match="limite de longueur"):
        LocalEmbedder("m", lambda _m: model)


def test_each_provider_declares_its_token_limit() -> None:
    from vigie.match.embedders import bedrock, openrouter

    model = FakeModel()
    model.max_seq_length = 384
    assert LocalEmbedder("m", lambda _m: model).max_tokens == 384
    assert bedrock.BedrockEmbedder("cohere.embed-v4", object()).max_tokens == 128_000
    assert bedrock.MAX_TOKENS == 128_000
    assert openrouter.MAX_TOKENS == 8_000


def test_local_encode_failure_is_a_safe_error() -> None:
    class Boom(FakeModel):
        def encode(self, texts: list[str], **options: Any) -> list[list[float]]:
            raise RuntimeError("texte-confidentiel")

    embedder = LocalEmbedder("m", lambda _m: Boom())
    with pytest.raises(EmbedderError) as exc:
        embedder.embed(["texte-confidentiel"], "document")
    assert "texte-confidentiel" not in str(exc.value)


def test_missing_extra_gives_an_actionable_message(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    def refuse(name: str) -> Any:
        raise ImportError(name)

    monkeypatch.setattr(importlib, "import_module", refuse)
    with pytest.raises(EmbedderError) as exc:
        load_sentence_transformer("m")
    assert "extra" in str(exc.value)


def test_unreadable_model_is_a_safe_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    class Module:
        @staticmethod
        def SentenceTransformer(model: str) -> Any:  # noqa: N802
            raise OSError("chemin-secret")

    monkeypatch.setattr(importlib, "import_module", lambda _name: Module)
    with pytest.raises(EmbedderError) as exc:
        load_sentence_transformer("m")
    assert "chemin-secret" not in str(exc.value)


# --- bedrock : Cohere Embed v4 (seule famille prise en charge) ---------------------------------

DEFAULT_DIM = 1536  # défaut du modèle (spec 1.3) ; 256, 512, 1024 ou 1536


class FakeBedrock:
    """Répond au format documenté ; ``by_type`` : forme « par type » (``embeddings.float``)."""

    def __init__(self, dim: int = DEFAULT_DIM, by_type: bool = False) -> None:
        self.dim = dim
        self.by_type = by_type
        self.calls: list[dict[str, Any]] = []

    def invoke_model(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        texts = json.loads(kwargs["body"])["texts"]
        vectors = [[0.5] * self.dim for _ in texts]
        payload = (
            {"response_type": "embeddings_by_type", "embeddings": {"float": vectors}}
            if self.by_type
            else {"response_type": "embeddings_floats", "embeddings": vectors}
        )
        return {"body": io.BytesIO(json.dumps(payload).encode())}


def test_request_follows_the_documented_cohere_v4_format() -> None:
    client = FakeBedrock()
    embedder = BedrockEmbedder(MODEL, client)
    assert embedder.dim == DEFAULT_DIM  # défaut du modèle quand rien n'est configuré
    vectors = embedder.embed(["a", "b", "c"], "query")
    assert len(vectors) == 3 and len(vectors[0]) == DEFAULT_DIM
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["modelId"] == MODEL
    assert call["contentType"] == call["accept"] == "application/json"
    assert json.loads(call["body"]) == {
        "texts": ["a", "b", "c"],
        "input_type": "search_query",
        "embedding_types": ["float"],
        "output_dimension": DEFAULT_DIM,
    }


@pytest.mark.parametrize("dim", [256, 512, 1024, 1536])
def test_output_dimension_comes_from_the_configuration(dim: int) -> None:
    client = FakeBedrock(dim)
    embedder = BedrockEmbedder(MODEL, client, dimensions=dim)
    assert embedder.dim == dim and embedder.name == f"bedrock:{MODEL}@{dim}"
    assert len(embedder.embed(["a"], "document")[0]) == dim
    assert json.loads(client.calls[0]["body"])["output_dimension"] == dim


@pytest.mark.parametrize("dim", [0, 100, 768, 2048, -1])
def test_unsupported_dimension_is_refused(dim: int) -> None:
    with pytest.raises(EmbedderError) as exc:
        BedrockEmbedder(MODEL, FakeBedrock(), dimensions=dim)
    assert "256, 512, 1024, 1536" in str(exc.value)


def test_name_includes_the_dimension_so_changing_it_re_encodes() -> None:
    names = {BedrockEmbedder(MODEL, dimensions=d).name for d in (256, 1024, 1536)}
    assert len(names) == 3 and f"bedrock:{MODEL}@1024" in names
    assert BedrockEmbedder(MODEL).name == f"bedrock:{MODEL}@1536"
    assert BedrockEmbedder("us.cohere.embed-v4:0").name != BedrockEmbedder(MODEL).name


@pytest.mark.parametrize("kind", ["query", "document"])
def test_input_type_depends_on_kind(kind: str) -> None:
    client = FakeBedrock()
    BedrockEmbedder(MODEL, client).embed(["a"], kind)  # type: ignore[arg-type]
    expected = "search_query" if kind == "query" else "search_document"
    assert json.loads(client.calls[0]["body"])["input_type"] == expected


IDENTIFIERS = [
    "cohere.embed-v4",
    "cohere.embed-v4:0",
    "us.cohere.embed-v4:0",
    "eu.cohere.embed-v4:0",
    "global.cohere.embed-v4:0",
    "us.cohere.embed-v4",
]


@pytest.mark.parametrize("model", IDENTIFIERS)
def test_identifiers_with_and_without_inference_profile_prefix_are_accepted(model: str) -> None:
    assert is_supported_model(model)
    client = FakeBedrock()
    BedrockEmbedder(model, client).embed(["a"], "document")
    assert client.calls[0]["modelId"] == model  # envoyé tel que configuré


@pytest.mark.parametrize(
    "model",
    [
        "amazon.titan-embed-text-v2:0",  # retiré : plus proposé dans us-west-1
        "cohere.embed-multilingual-v3",  # retiré
        "cohere.embed-english-v3",
        "cohere.embed-v3",
        "cohere.embed-v40",
        "cohere.embed-v4:",
        "cohere.embed-v4:latest",
        "apac.cohere.embed-v4:0",  # préfixe hors de la liste de la spec
        "xus.cohere.embed-v4:0",
        "us.global.cohere.embed-v4:0",
        "arn:aws:bedrock:us-west-1:123456789012:inference-profile/us.cohere.embed-v4:0",
        "autre",
        "",
    ],
)
def test_other_models_are_refused_citing_the_accepted_forms(model: str) -> None:
    assert not is_supported_model(model)
    with pytest.raises(EmbedderError) as exc:
        BedrockEmbedder(model, FakeBedrock())
    assert ACCEPTED_FORMS in str(exc.value) and "Cohere Embed v4" in str(exc.value)


def test_large_batches_are_split_at_96() -> None:
    client = FakeBedrock()
    texts = [f"t{n}" for n in range(MAX_TEXTS + 5)]
    vectors = BedrockEmbedder(MODEL, client).embed(texts, "document")
    assert len(vectors) == len(texts) and MAX_TEXTS == 96
    assert [len(json.loads(c["body"])["texts"]) for c in client.calls] == [MAX_TEXTS, 5]


def test_both_documented_response_shapes_are_read() -> None:
    for by_type in (False, True):
        vectors = BedrockEmbedder(MODEL, FakeBedrock(by_type=by_type)).embed(["a", "b"], "query")
        assert len(vectors) == 2 and len(vectors[0]) == DEFAULT_DIM


def client_error(code: str, message: str = "texte-aws-confidentiel") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "InvokeModel")


class Failing:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def invoke_model(self, **_kwargs: Any) -> Any:
        raise self.error


def test_errors_expose_only_the_aws_error_code() -> None:
    embedder = BedrockEmbedder(MODEL, Failing(client_error("AccessDeniedException")))
    with pytest.raises(EmbedderError) as exc:
        embedder.embed(["texte-offre"], "document")
    assert "AccessDeniedException" in str(exc.value)
    assert "texte-aws-confidentiel" not in str(exc.value) and "texte-offre" not in str(exc.value)


def test_transport_error_is_generic() -> None:
    with pytest.raises(EmbedderError):
        BedrockEmbedder(MODEL, Failing(BotoCoreError())).embed(["x"], "document")


def answer(payload: Any) -> Any:
    class Fake:
        def invoke_model(self, **_kwargs: Any) -> Any:
            return {"body": io.BytesIO(json.dumps(payload).encode())}

    return Fake()


@pytest.mark.parametrize(
    "payload",
    [
        [1],
        {},
        {"embeddings": "abc"},
        {"embeddings": [["x"], ["y"]]},
        {"embeddings": {"int8": [[1], [2]]}},  # le type demandé (float) est absent
        {"embeddings": {"float": "abc"}},
        {"embeddings": {"float": [[0.1] * 1536]}},  # un vecteur pour deux textes
        {"embeddings": [[0.1] * 1536]},
        {"embeddings": None},
    ],
)
def test_anything_but_the_two_documented_shapes_is_refused(payload: Any) -> None:
    with pytest.raises(EmbedderError):
        BedrockEmbedder(MODEL, answer(payload)).embed(["a", "b"], "document")


def test_non_json_response_is_refused() -> None:
    class Bad:
        def invoke_model(self, **_kwargs: Any) -> Any:
            return {"body": io.BytesIO(b"pas du json")}

    with pytest.raises(EmbedderError):
        BedrockEmbedder(MODEL, Bad()).embed(["a"], "document")


def test_wrong_dimension_in_the_response_is_refused_by_the_embedder_itself() -> None:
    short = {"embeddings": [[0.1] * 1024, [0.1] * 1024]}
    with pytest.raises(EmbedderError) as exc:
        BedrockEmbedder(MODEL, answer(short), dimensions=1536).embed(["a", "b"], "document")
    assert "dimension" in str(exc.value)
    ok = BedrockEmbedder(MODEL, answer(short), dimensions=1024).embed(["a", "b"], "document")
    assert len(ok) == 2


def test_client_is_created_lazily_in_the_configured_region(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import boto3

    created: list[tuple[str, Any]] = []

    def fake_client(service: str, **kwargs: Any) -> FakeBedrock:
        created.append((service, kwargs))
        return FakeBedrock()

    monkeypatch.setattr(boto3, "client", fake_client)
    embedder = BedrockEmbedder(MODEL, region="us-west-1")
    assert created == []  # rien avant le premier appel
    embedder.embed(["x"], "document")
    embedder.embed(["y"], "document")
    assert [service for service, _ in created] == ["bedrock-runtime"]
    assert created[0][1]["region_name"] == "us-west-1"

    created.clear()
    BedrockEmbedder(MODEL).embed(["x"], "document")  # sans région : celle de la session AWS
    assert created[0][1]["region_name"] is None


def test_region_errors_are_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    import boto3

    def no_region(*_a: Any, **_k: Any) -> Any:
        raise BotoCoreError()

    monkeypatch.setattr(boto3, "client", no_region)
    with pytest.raises(EmbedderError):
        BedrockEmbedder(MODEL).embed(["x"], "document")


def test_build_embedder_passes_region_and_dimensions(monkeypatch: pytest.MonkeyPatch) -> None:
    embedder = build_embedder(
        "bedrock", "us.cohere.embed-v4:0", region="us-west-1", dimensions=1024
    )
    assert isinstance(embedder, BedrockEmbedder)
    assert embedder.name == "bedrock:us.cohere.embed-v4:0@1024"

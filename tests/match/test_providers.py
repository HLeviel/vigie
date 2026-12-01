import io
import json
from typing import Any

import pytest
from botocore.exceptions import BotoCoreError, ClientError

from vigie.match.embedders import base
from vigie.match.embedders.base import EmbedderError, build_embedder
from vigie.match.embedders.bedrock import DIMENSIONS, MAX_TEXTS, BedrockEmbedder
from vigie.match.embedders.local import LocalEmbedder, load_sentence_transformer

MODEL = "cohere.embed-v4"


# --- registre -------------------------------------------------------------------------------------


def test_both_providers_are_registered() -> None:
    import vigie.match.embedders  # noqa: F401

    assert {"local", "bedrock"} <= set(base.REGISTRY)


def test_build_embedder_uses_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeBedrock()
    monkeypatch.setitem(base.REGISTRY, "bedrock", lambda model: BedrockEmbedder(model, client))
    assert build_embedder("bedrock", MODEL).name == f"bedrock:{MODEL}"


# --- local ----------------------------------------------------------------------------------------


class FakeModel:
    def __init__(self, dim: int = 3) -> None:
        self.dim = dim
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


# --- bedrock : Cohere Embed v4 (seul modèle pris en charge) ------------------------------------


class FakeBedrock:
    """Répond au format documenté ; ``by_type`` : forme « par type » (``embeddings.float``)."""

    def __init__(self, vector: list[float] | None = None, by_type: bool = False) -> None:
        self.vector = vector if vector is not None else [0.5] * DIMENSIONS
        self.by_type = by_type
        self.calls: list[dict[str, Any]] = []

    def invoke_model(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        texts = json.loads(kwargs["body"])["texts"]
        vectors = [self.vector for _ in texts]
        payload = (
            {"response_type": "embeddings_by_type", "embeddings": {"float": vectors}}
            if self.by_type
            else {"response_type": "embeddings_floats", "embeddings": vectors}
        )
        return {"body": io.BytesIO(json.dumps(payload).encode())}


def test_request_follows_the_documented_cohere_v4_format() -> None:
    client = FakeBedrock()
    embedder = BedrockEmbedder(MODEL, client)
    assert embedder.name == f"bedrock:{MODEL}" and embedder.dim == DIMENSIONS == 1024
    vectors = embedder.embed(["a", "b", "c"], "query")
    assert len(vectors) == 3 and len(vectors[0]) == 1024
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["modelId"] == MODEL
    assert call["contentType"] == call["accept"] == "application/json"
    assert json.loads(call["body"]) == {
        "texts": ["a", "b", "c"],
        "input_type": "search_query",
        "embedding_types": ["float"],
        "output_dimension": 1024,
    }


@pytest.mark.parametrize("model", ["cohere.embed-v4", "cohere.embed-v4:0"])
def test_both_documented_identifiers_are_accepted_and_sent_as_given(model: str) -> None:
    client = FakeBedrock()
    BedrockEmbedder(model, client).embed(["a"], "document")
    assert client.calls[0]["modelId"] == model


def test_documents_use_search_document() -> None:
    client = FakeBedrock()
    BedrockEmbedder(MODEL, client).embed(["a"], "document")
    assert json.loads(client.calls[0]["body"])["input_type"] == "search_document"


def test_large_batches_are_split_at_the_documented_limit() -> None:
    client = FakeBedrock()
    texts = [f"t{n}" for n in range(MAX_TEXTS + 5)]
    vectors = BedrockEmbedder(MODEL, client).embed(texts, "document")
    assert len(vectors) == len(texts) and MAX_TEXTS == 96
    assert [len(json.loads(c["body"])["texts"]) for c in client.calls] == [MAX_TEXTS, 5]


def test_both_documented_response_shapes_are_read() -> None:
    for by_type in (False, True):
        vectors = BedrockEmbedder(MODEL, FakeBedrock(by_type=by_type)).embed(["a", "b"], "query")
        assert len(vectors) == 2 and len(vectors[0]) == DIMENSIONS


@pytest.mark.parametrize(
    "model",
    [
        "amazon.titan-embed-text-v2:0",
        "cohere.embed-multilingual-v3",
        "cohere.embed-english-v3",
        "cohere.embed-v3",
        "autre",
        "",
    ],
)
def test_other_models_are_refused_not_guessed(model: str) -> None:
    with pytest.raises(EmbedderError) as exc:
        BedrockEmbedder(model, FakeBedrock())
    assert "Cohere Embed v4" in str(exc.value)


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


@pytest.mark.parametrize(
    "payload",
    [
        b"pas du json",
        b"[1]",
        b"{}",
        b'{"embeddings": [[1.0]]}',  # un vecteur pour deux textes
        b'{"embeddings": "abc"}',
        b'{"embeddings": [["x"], ["y"]]}',
        b'{"embeddings": {"int8": [[1], [2]]}}',  # le type demandé (float) est absent
    ],
)
def test_malformed_or_miscounted_response_is_refused(payload: bytes) -> None:
    class Bad:
        def invoke_model(self, **_kwargs: Any) -> Any:
            return {"body": io.BytesIO(payload)}

    with pytest.raises(EmbedderError):
        BedrockEmbedder(MODEL, Bad()).embed(["a", "b"], "document")


def test_client_is_created_lazily_and_region_errors_are_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import boto3

    created: list[tuple[str, Any]] = []

    def fake_client(service: str, **kwargs: Any) -> FakeBedrock:
        created.append((service, kwargs))
        return FakeBedrock()

    monkeypatch.setattr(boto3, "client", fake_client)
    embedder = BedrockEmbedder(MODEL)
    assert created == []  # rien avant le premier appel
    embedder.embed(["x"], "document")
    embedder.embed(["y"], "document")
    assert [service for service, _ in created] == ["bedrock-runtime"]

    def no_region(*_a: Any, **_k: Any) -> Any:
        raise BotoCoreError()

    monkeypatch.setattr(boto3, "client", no_region)
    with pytest.raises(EmbedderError):
        BedrockEmbedder(MODEL).embed(["x"], "document")

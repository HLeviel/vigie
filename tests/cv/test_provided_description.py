"""`cv context | draft | make` et la description fournie de l'offre (spec cv 1.13, section 4)."""

import json
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import EndpointConnectionError

from tests.cv.make_helpers import invoke, offer, prepare_environment
from tests.radar.test_state import BUCKET, FakeS3, client_error
from vigie.cv.store import CvRunStore
from vigie.radar import database
from vigie.radar.descriptions import offer_file_name
from vigie.radar.state import S3State
from vigie.radar.store import Store

PROVIDED = "Description complète fournie : moteur RAG sur AWS, Python, SQL et pipelines. " * 8


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return prepare_environment(tmp_path, monkeypatch)


@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch) -> FakeS3:
    fake = FakeS3()
    monkeypatch.setattr(database, "state_for", lambda settings: S3State(BUCKET, client=fake))
    return fake


def uid_of(env: dict[str, Any]) -> str:
    return str(env["offers"][0].uid)


def context_of(env: dict[str, Any]) -> dict[str, Any]:
    out = env["dir"] / "ctx.json"
    result = invoke(env, "context", uid_of(env), "--output", str(out))
    assert result.exit_code == 0, result.output
    return json.loads(out.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def provide(s3: FakeS3, env: dict[str, Any]) -> None:
    s3.put_file(f"offres/{offer_file_name(uid_of(env))}", PROVIDED.encode())


# --- context ---------------------------------------------------------------------------------


def test_context_uses_the_provided_description_and_says_so(env: dict[str, Any], s3: FakeS3) -> None:
    provide(s3, env)
    ctx = context_of(env)
    assert ctx["offer"]["description_kind"] == "complète"
    assert "Description complète fournie" in ctx["offer"]["description"]
    assert s3.puts == []  # l'état S3 est lu, jamais réécrit


def test_context_without_a_provided_file_keeps_the_extract_and_says_so(
    env: dict[str, Any], s3: FakeS3
) -> None:
    ctx = context_of(env)
    assert ctx["offer"]["description_kind"] == "extrait"
    assert ctx["offer"]["description"].startswith("Nous recherchons un ingénieur IA")
    assert s3.file_gets and s3.puts == []


def test_context_without_a_bucket_reads_nothing_and_stays_an_extract(
    env: dict[str, Any],
) -> None:
    assert context_of(env)["offer"]["description_kind"] == "extrait"


def test_only_the_requested_offer_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    two = [offer(source_id="a"), offer(source_id="b")]
    env = prepare_environment(tmp_path, monkeypatch, offers=two)
    fake = FakeS3()
    monkeypatch.setattr(database, "state_for", lambda settings: S3State(BUCKET, client=fake))
    fake.put_file(f"offres/{offer_file_name(two[1].uid)}", PROVIDED.encode())
    assert context_of(env)["offer"]["description_kind"] == "extrait"  # offre « a »
    assert [key for key, _ in fake.file_gets] == [f"offres/{offer_file_name(two[0].uid)}"]


def test_a_read_error_keeps_the_extract_and_does_not_stop_the_command(
    env: dict[str, Any], s3: FakeS3
) -> None:
    s3.file_error = client_error("AccessDenied")
    assert context_of(env)["offer"]["description_kind"] == "extrait"
    s3.file_error = EndpointConnectionError(endpoint_url="https://s3.example.org")
    assert context_of(env)["offer"]["description_kind"] == "extrait"


def test_an_unusable_file_is_ignored(env: dict[str, Any], s3: FakeS3) -> None:
    s3.put_file(f"offres/{offer_file_name(uid_of(env))}", b"trop court")
    assert context_of(env)["offer"]["description_kind"] == "extrait"


def test_the_description_is_loaded_into_the_local_base_but_the_state_is_not_pushed(
    env: dict[str, Any], s3: FakeS3
) -> None:
    provide(s3, env)
    context_of(env)
    with Store.open(env["db"]) as store:
        assert store.provided_etag(uid_of(env)) == '"f1"'
    assert s3.puts == []
    context_of(env)  # deuxième lecture : conditionnelle
    assert s3.file_gets[-1][1] == '"f1"'


# --- draft et make ---------------------------------------------------------------------------


def test_context_loads_the_provided_description(env: dict[str, Any], s3: FakeS3) -> None:
    provide(s3, env)
    result = invoke(env, "context", uid_of(env))
    assert result.exit_code == 0, result.output
    assert s3.file_gets and s3.puts == []


def test_make_reports_the_description_in_the_report_and_in_cv_runs(
    env: dict[str, Any], s3: FakeS3
) -> None:
    provide(s3, env)
    out = env["dir"] / "out"
    result = invoke(env, "make", uid_of(env), "--no-llm", "--output", str(out))
    assert result.exit_code in (0, 6), result.output
    assert json.loads((out / "rapport.json").read_text(encoding="utf-8"))["description"] == (
        "complète"
    )
    context = json.loads((out / "contexte.json").read_text(encoding="utf-8"))
    assert context["offer"]["description_kind"] == "complète"
    with Store.open(env["db"]) as store:
        [run] = CvRunStore(store).list_for(uid_of(env))
    assert run.offer_description == "complète"


def test_make_without_a_provided_description_says_extract(env: dict[str, Any], s3: FakeS3) -> None:
    out = env["dir"] / "out"
    result = invoke(env, "make", uid_of(env), "--no-llm", "--output", str(out))
    assert result.exit_code in (0, 6), result.output
    assert json.loads((out / "rapport.json").read_text(encoding="utf-8"))["description"] == (
        "extrait"
    )
    with Store.open(env["db"]) as store:
        [run] = CvRunStore(store).list_for(uid_of(env))
    assert run.offer_description == "extrait"

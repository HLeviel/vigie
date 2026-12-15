"""`vigie match score` et les descriptions fournies (spec match 1.8, section 10)."""

import json
from pathlib import Path

import pytest

from tests.match.cli_helpers import invoke
from tests.match.helpers import NOW
from tests.radar.factories import make_offer
from tests.radar.test_state import BUCKET, FakeS3
from vigie.match.store import ScoreStore
from vigie.radar import database
from vigie.radar.descriptions import offer_file_name
from vigie.radar.models import SourceReport
from vigie.radar.state import S3State
from vigie.radar.store import Store

Setup = dict[str, Path]
SHORT = make_offer(source_id="S", title="Ingénieur IA", description="python")
LONG = "python sql rag amazon web services langchain embeddings pipelines données. " * 8


@pytest.fixture
def s3(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> FakeS3:
    fake = FakeS3()
    monkeypatch.setattr(database, "state_for", lambda settings: S3State(BUCKET, client=fake))
    return fake


def prepare(setup: Setup) -> None:
    with Store.open(setup["db"]) as store:
        store.insert_offer(SHORT, NOW)
        store.start_run("run-1", NOW)
        store.finish_run("run-1", NOW, "success")


def confidence_of(setup: Setup) -> str:
    with Store.open(setup["db"]) as store:
        [(uid,)] = [(o.uid,) for o in store.pending_offers()]
        rows = store.connection.execute(
            "SELECT details FROM scores WHERE uid = ? AND stage = 'hybrid'", (uid,)
        ).fetchall()
    assert len(rows) == 1
    return str(json.loads(rows[0][0])["confidence"])


def test_a_provided_description_rescores_the_offer_out_of_low_confidence(
    setup: Setup, s3: FakeS3
) -> None:
    prepare(setup)
    first = invoke(setup, "score")
    assert first.exit_code == 0, first.output
    assert "descriptions : vérifiées=1 chargées=0" in first.output and "scorées=1" in first.output
    assert confidence_of(setup) == "faible"
    s3.put_file(f"offres/{offer_file_name(SHORT.uid)}", LONG.encode())
    second = invoke(setup, "score")
    assert second.exit_code == 0, second.output
    assert "chargées=1" in second.output and "à scorer=1 scorées=1" in second.output
    assert confidence_of(setup) == "normale"  # sortie de la confiance faible
    with Store.open(setup["db"]) as store:
        owners = store.connection.execute(
            "SELECT COUNT(*) FROM embeddings WHERE owner = ?", (f"offer:{SHORT.uid}",)
        ).fetchone()[0]
    assert owners == 2  # embedding de l'extrait gardé, nouveau pour le nouveau texte (empreinte)


def test_an_unchanged_description_is_not_rescored_and_the_read_is_conditional(
    setup: Setup, s3: FakeS3
) -> None:
    prepare(setup)
    s3.put_file(f"offres/{offer_file_name(SHORT.uid)}", LONG.encode())
    invoke(setup, "score")
    again = invoke(setup, "score")
    assert "inchangées=1" in again.output and "à scorer=0 scorées=0" in again.output
    assert s3.file_gets[-1][1] == '"f1"'  # If-None-Match avec l'ETag déjà chargé


def test_a_corrected_file_rescores_again(setup: Setup, s3: FakeS3) -> None:
    prepare(setup)
    key = f"offres/{offer_file_name(SHORT.uid)}"
    s3.put_file(key, LONG.encode())
    invoke(setup, "score")
    s3.put_file(key, (LONG + " Poste ouvert aux profils juniors.").encode())
    result = invoke(setup, "score")
    assert "chargées=1" in result.output and "à scorer=1 scorées=1" in result.output


def test_report_rows_are_attached_to_the_last_radar_run_and_accumulate(
    setup: Setup, s3: FakeS3
) -> None:
    prepare(setup)
    with Store.open(setup["db"]) as store:
        store.add_run_source("run-1", SourceReport(source="match", fetched=3, new=3))
    s3.put_file(f"offres/{offer_file_name(SHORT.uid)}", LONG.encode())
    invoke(setup, "score")
    with Store.open(setup["db"]) as store:
        [run] = store.recent_runs(1)
        rows = {r["source"]: r for r in run["sources"]}
    assert run["run_id"] == "run-1" and {"descriptions", "match"} <= set(rows)
    assert (rows["descriptions"]["fetched"], rows["descriptions"]["new"]) == (1, 1)
    assert (rows["match"]["fetched"], rows["match"]["new"]) == (3 + 1, 3 + 1)  # compteurs ajoutés


def test_a_scoring_success_clears_an_earlier_failure_on_the_same_run(
    setup: Setup, s3: FakeS3
) -> None:
    prepare(setup)
    with Store.open(setup["db"]) as store:
        store.add_run_source(
            "run-1", SourceReport(source="match", errors=1, error_message="EmbedderError: x")
        )
    assert invoke(setup, "score").exit_code == 0
    with Store.open(setup["db"]) as store:
        [run] = store.recent_runs(1)
        match_row = next(r for r in run["sources"] if r["source"] == "match")
    assert match_row["error_message"] is None


def test_without_a_recorded_run_nothing_is_attached(setup: Setup, s3: FakeS3) -> None:
    with Store.open(setup["db"]) as store:
        store.insert_offer(SHORT, NOW)
    assert invoke(setup, "score").exit_code == 0
    with Store.open(setup["db"]) as store:
        assert store.recent_runs(1) == []


def test_dry_run_loads_in_memory_and_writes_nothing(setup: Setup, s3: FakeS3) -> None:
    prepare(setup)
    s3.put_file(f"offres/{offer_file_name(SHORT.uid)}", LONG.encode())
    result = invoke(setup, "score", "--dry-run")
    assert result.exit_code == 0 and "chargées=1" in result.output
    with Store.open(setup["db"]) as store:
        assert store.provided_etag(SHORT.uid) is None
        assert ScoreStore(store).count() == 0
        assert store.recent_runs(1)[0]["sources"] == []
    assert s3.puts == []


def test_without_a_bucket_no_description_is_read(setup: Setup) -> None:
    prepare(setup)
    result = invoke(setup, "score")
    assert result.exit_code == 0 and "descriptions :" not in result.output

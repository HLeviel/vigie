"""`collect`, `notify`, `export` et le chargement des descriptions fournies par `run`."""

import json
import stat
from pathlib import Path
from typing import Any

import pytest

from tests.radar import test_cli_m2
from tests.radar.factories import FakeSource, make_offer
from tests.radar.test_cli_m2 import Env, offers, runner, with_s3
from tests.radar.test_state import BUCKET
from vigie.radar import cli
from vigie.radar.descriptions import offer_file_name
from vigie.radar.digest import SCORING_UNAVAILABLE
from vigie.radar.http import SourceHttpError
from vigie.radar.models import SourceReport
from vigie.radar.state import S3State
from vigie.radar.store import Store

env = test_cli_m2.env  # fixture partagée

LONG = "Mission : concevoir des pipelines de données en Python et industrialiser le RAG. " * 6


def invoke(env: Env, command: str, *extra: str) -> Any:
    return runner.invoke(
        cli.root,
        ["radar", command, "--config", str(env.config), "--db", str(env.db), *extra],
    )


def last_run_id(env: Env) -> str:
    with Store.open(env.db) as store:
        return str(store.recent_runs(1)[0]["run_id"])


# --- run : les descriptions fournies sont chargées entre la collecte et le digest ----------


def test_run_loads_provided_descriptions_from_a_directory_and_marks_the_digest(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(3)))
    folder = tmp_path / "descriptions"
    folder.mkdir()
    (folder / "adzuna_1.md").write_text(LONG, encoding="utf-8")
    result = env.run("--descriptions", str(folder))
    assert result.exit_code == 0, result.output
    assert (
        "descriptions : vérifiées=3 chargées=1 inchangées=0 ignorées=0 erreurs=0" in result.output
    )
    [digest] = env.sender.digests
    assert {i.uid: i.full_description for i in digest.items} == {
        "adzuna:0": False,
        "adzuna:1": True,
        "adzuna:2": False,
    }
    with Store.open(env.db) as store:
        [run] = store.recent_runs(1)
        row = next(s for s in run["sources"] if s["source"] == "descriptions")
        assert (row["fetched"], row["new"]) == (3, 1)


def test_run_without_a_description_source_adds_no_descriptions_line(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    result = env.run()
    assert "descriptions :" not in result.output


def test_run_reads_descriptions_from_the_state_bucket(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_s3(env, monkeypatch)
    env.s3.put_file("offres/adzuna_0.md", LONG.encode())
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    result = env.run()
    assert result.exit_code == 0, result.output
    assert "chargées=1" in result.output
    assert [i.full_description for i in env.sender.digests[0].items] == [True, False]


def test_run_dry_run_loads_in_memory_only(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    folder = tmp_path / "d"
    folder.mkdir()
    (folder / "adzuna_0.md").write_text(LONG, encoding="utf-8")
    result = env.run("--dry-run", "--descriptions", str(folder))
    assert result.exit_code == 0 and "chargées=1" in result.output
    assert not env.db.exists()


def test_s3_read_error_on_a_description_does_not_change_the_exit_code(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.radar.test_state import client_error

    with_s3(env, monkeypatch)
    env.s3.file_error = client_error("AccessDenied")
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    result = env.run()
    assert result.exit_code == 0, result.output
    assert "erreurs=2" in result.output


# --- collect -------------------------------------------------------------------------------


def test_collect_stores_without_scoring_digest_or_email(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(3)))
    result = invoke(env, "collect")
    assert result.exit_code == 0, result.output
    assert "nouvelles=3" in result.output and "offres à notifier : 3" in result.output
    assert "digest" not in result.output and env.sender_built == 0 and not env.sender.digests
    with Store.open(env.db) as store:
        assert store.count_pending() == 3


def test_collect_exit_codes_follow_the_run_status(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.use_source(
        monkeypatch, FakeSource("adzuna", [], error=SourceHttpError("adzuna : HTTP 500", 500))
    )
    assert invoke(env, "collect").exit_code == 2


def test_collect_dry_run_writes_nothing_and_pushes_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_s3(env, monkeypatch)
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    result = invoke(env, "collect", "--dry-run")
    assert result.exit_code == 0 and "dry-run : rien n'a été écrit" in result.output
    assert not env.db.exists() and env.s3.puts == []


def test_collect_syncs_the_state_and_stops_on_a_read_failure(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.radar.test_state import client_error

    with_s3(env, monkeypatch)
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    ok = invoke(env, "collect")
    assert ok.exit_code == 0 and "état S3 : synchronisé" in ok.output
    env.s3.get_error = client_error("AccessDenied")
    assert invoke(env, "collect").exit_code == 5


def test_collect_exits_5_when_the_state_cannot_be_written(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.radar.test_state import client_error

    with_s3(env, monkeypatch)
    env.s3.put_error = client_error("AccessDenied", "PutObject")
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    assert invoke(env, "collect").exit_code == 5


# --- notify --------------------------------------------------------------------------------


def test_collect_then_notify_is_equivalent_to_run(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(3)))
    invoke(env, "collect")
    result = invoke(env, "notify")
    assert result.exit_code == 0, result.output
    assert "digest : envoyé (3 offre(s) affichée(s) sur 3 à notifier)" in result.output
    [digest] = env.sender.digests
    assert [i.title for i in digest.items] == [f"Data Engineer {i}" for i in range(3)]
    with Store.open(env.db) as store:
        assert store.count_pending() == 0
    assert invoke(env, "notify").exit_code == 0 and len(env.sender.digests) == 1  # rien de neuf


def test_notify_never_collects(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    invoke(env, "collect")
    calls = env.source_calls
    invoke(env, "notify")
    assert env.source_calls == calls


def test_notify_exit_code_is_the_status_of_the_last_run_then_the_priority(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.use_source(
        monkeypatch, FakeSource("adzuna", [], error=SourceHttpError("adzuna : HTTP 500", 500))
    )
    invoke(env, "collect")
    assert invoke(env, "notify").exit_code == 2  # toutes les sources en échec
    env.sender.fail = True
    assert invoke(env, "notify").exit_code == 4  # l'envoi prime sur 2


def test_notify_after_a_scoring_failure_exits_6_and_sorts_by_date(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    invoke(env, "collect")
    with Store.open(env.db) as store:
        run_id = str(store.recent_runs(1)[0]["run_id"])
        store.add_run_source(
            run_id, SourceReport(source="match", errors=1, error_message="EmbedderError: x")
        )
    result = invoke(env, "notify")
    assert result.exit_code == 6, result.output
    assert env.sender.digests[0].note == SCORING_UNAVAILABLE


def test_notify_with_a_failed_llm_stage_still_sends_and_exits_6(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    invoke(env, "collect")
    with Store.open(env.db) as store:
        store.add_run_source(
            last_run_id(env),
            SourceReport(source="match:llm", errors=1, error_message="JudgeUnavailable: x"),
        )
    result = invoke(env, "notify")
    assert result.exit_code == 6 and len(env.sender.digests) == 1  # le digest part quand même


def test_notify_loads_descriptions_records_the_row_and_can_be_repeated(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    invoke(env, "collect")
    folder = tmp_path / "d"
    folder.mkdir()
    (folder / "adzuna_0.md").write_text(LONG, encoding="utf-8")
    first = invoke(env, "notify", "--no-email", "--descriptions", str(folder))
    assert first.exit_code == 0 and "chargées=1" in first.output
    assert "envoi désactivé (--no-email)" in first.output
    second = invoke(env, "notify", "--no-email", "--descriptions", str(folder))
    assert second.exit_code == 0 and "inchangées=1" in second.output  # la ligne est réécrite
    with Store.open(env.db) as store:
        assert store.count_pending() == 2  # --no-email : rien n'est marqué


def test_notify_without_a_database_is_a_configuration_error(env: Env) -> None:
    result = invoke(env, "notify")
    assert result.exit_code == 1 and "vigie radar collect" in result.output


def test_notify_with_a_database_but_no_recorded_run(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with Store.open(env.db) as store:
        store.insert_offer(make_offer(source_id="9"), make_offer().fetched_at)
    folder = tmp_path / "d"
    folder.mkdir()
    result = invoke(env, "notify", "--descriptions", str(folder))
    assert result.exit_code == 0, result.output
    assert "descriptions : vérifiées=1" in result.output


def test_notify_syncs_the_state_and_reads_descriptions_from_the_bucket(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_s3(env, monkeypatch)
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    invoke(env, "collect")
    env.s3.put_file("offres/adzuna_1.md", LONG.encode())
    puts = len(env.s3.puts)
    result = invoke(env, "notify")
    assert result.exit_code == 0, result.output
    assert "chargées=1" in result.output and len(env.s3.puts) == puts + 1
    assert [i.full_description for i in env.sender.digests[0].items] == [False, True]


def test_notify_exits_5_when_the_state_cannot_be_pulled(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.radar.test_state import client_error

    with_s3(env, monkeypatch)
    env.s3.get_error = client_error("AccessDenied")
    assert invoke(env, "notify").exit_code == 5


def test_notify_exits_5_when_the_state_cannot_be_pushed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.radar.test_state import client_error

    with_s3(env, monkeypatch)
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    invoke(env, "collect")
    env.s3.put_error = client_error("AccessDenied", "PutObject")
    assert invoke(env, "notify").exit_code == 5


# --- export --------------------------------------------------------------------------------


def read_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_export_lists_new_offers_without_description_with_exact_fields(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(3)))
    invoke(env, "collect")
    with Store.open(env.db) as store:
        store.set_provided_description("adzuna:1", LONG, "h", None, make_offer().fetched_at)
    out = tmp_path / "offres.jsonl"
    result = invoke(env, "export", "--output", str(out))
    assert result.exit_code == 0, result.output
    assert "export : 2 offre(s)" in result.output
    lines = read_lines(out)
    assert [line["uid"] for line in lines] == ["adzuna:0", "adzuna:2"]
    assert set(lines[0]) == {"uid", "source", "url", "key", "has_full_description"}
    assert lines[0] == {
        "uid": "adzuna:0",
        "source": "adzuna",
        "url": "https://example.org/offre/1",
        "key": "adzuna_0",
        "has_full_description": False,
    }
    assert "Data Engineer" not in out.read_text()  # ni titre ni entreprise
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert "Data Engineer" not in result.output and "adzuna:" not in result.output  # compteurs


def test_export_all_includes_offers_that_already_have_a_description(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    invoke(env, "collect")
    with Store.open(env.db) as store:
        store.set_provided_description("adzuna:1", LONG, "h", None, make_offer().fetched_at)
    out = tmp_path / "all.jsonl"
    assert invoke(env, "export", "--all", "--output", str(out)).exit_code == 0
    assert {line["uid"]: line["has_full_description"] for line in read_lines(out)} == {
        "adzuna:0": False,
        "adzuna:1": True,
    }


def test_export_selects_the_run_and_leaves_out_filtered_offers(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    invoke(env, "collect")
    first = last_run_id(env)
    env.use_source(
        monkeypatch,
        FakeSource(
            "adzuna",
            [make_offer(source_id="7", title="Comptable", description="Tenue des comptes")],
        ),
    )
    invoke(env, "collect")
    second = last_run_id(env)
    out = tmp_path / "o.jsonl"
    invoke(env, "export", "--run", first, "--output", str(out))
    assert [line["uid"] for line in read_lines(out)] == ["adzuna:0", "adzuna:1"]
    invoke(env, "export", "--run", second, "--output", str(out))
    assert read_lines(out) == []  # « Comptable » est filtrée (require_any) : jamais exportée
    invoke(env, "export", "--output", str(out))  # last = la deuxième exécution
    assert read_lines(out) == []


def test_export_to_standard_output_keeps_messages_on_standard_error(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    invoke(env, "collect")
    result = invoke(env, "export", "--output", "-")
    assert result.exit_code == 0
    assert [json.loads(line)["uid"] for line in result.stdout.splitlines()] == ["adzuna:0"]


def test_export_errors(env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert invoke(env, "export", "--output", str(tmp_path / "x")).exit_code == 1  # pas de base
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    invoke(env, "collect")
    assert invoke(env, "export").exit_code == 1  # --output obligatoire
    unknown = invoke(env, "export", "--run", "inconnu", "--output", str(tmp_path / "x"))
    assert unknown.exit_code == 1 and "exécution inconnue" in unknown.output
    assert not (tmp_path / "x").exists()


def test_export_reads_the_state_without_writing_it(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from vigie.radar import database

    with_s3(env, monkeypatch)
    monkeypatch.setattr(database, "state_for", lambda settings: S3State(BUCKET, client=env.s3))
    env.use_source(monkeypatch, FakeSource("adzuna", offers(1)))
    invoke(env, "collect")
    puts = len(env.s3.puts)
    env.db.unlink()
    out = tmp_path / "o.jsonl"
    assert invoke(env, "export", "--output", str(out)).exit_code == 0
    assert len(env.s3.puts) == puts and read_lines(out)[0]["uid"] == "adzuna:0"


# --- digest : mention de la description -----------------------------------------------------


def test_digest_command_loads_descriptions_from_a_directory(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env.use_source(monkeypatch, FakeSource("adzuna", offers(2)))
    invoke(env, "collect")
    folder = tmp_path / "d"
    folder.mkdir()
    (folder / offer_file_name("adzuna:0")).write_text(LONG, encoding="utf-8")
    result = invoke(env, "digest", "--output", "-", "--descriptions", str(folder))
    assert result.exit_code == 0, result.output
    assert "description complète" in result.stdout
    assert "extrait seulement · fichier : adzuna_1.md" in result.stdout

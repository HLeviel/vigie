"""`vigie match score` et `vigie match explain` (spec match, section 10)."""

import json
from pathlib import Path

import pytest

from tests.match.cli_helpers import fill_offers, invoke
from tests.match.fakes import FakeEmbedder
from tests.match.helpers import NOW, make_offers
from vigie.match import cli as match_cli
from vigie.match.embedders import base
from vigie.match.store import ScoreStore
from vigie.radar.store import Store

Setup = dict[str, Path]


def score_count(setup: Setup) -> int:
    with Store.open(setup["db"]) as store:
        return ScoreStore(store).count()


def test_score_scores_pending_offers_and_prints_counters_only(setup: Setup) -> None:
    fill_offers(setup)
    result = invoke(setup, "score")
    assert result.exit_code == 0, result.output
    assert "à scorer=4 scorées=4 exclues=1" in result.output
    assert score_count(setup) == 4
    for offer in make_offers():
        assert offer.title not in result.output
    again = invoke(setup, "score")
    assert "à scorer=0 scorées=0" in again.output


def test_all_rescores_notified_offers_that_the_default_run_skips(setup: Setup) -> None:
    fill_offers(setup)
    invoke(setup, "score")
    with Store.open(setup["db"]) as store:
        store.mark_notified([o.uid for o in make_offers()], NOW)
    assert "à scorer=0" in invoke(setup, "score").output
    result = invoke(setup, "score", "--all")
    assert result.exit_code == 0, result.output
    assert "à scorer=4 scorées=4" in result.output


def test_dry_run_writes_nothing(setup: Setup) -> None:
    fill_offers(setup)
    result = invoke(setup, "score", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "à scorer=4 scorées=4" in result.output
    assert "dry-run : rien n'a été écrit" in result.output
    assert score_count(setup) == 0


class Broken(FakeEmbedder):
    def embed(self, texts: list[str], kind: str) -> list[list[float]]:  # type: ignore[override]
        raise base.EmbedderError("panne fictive")


def test_provider_failure_exits_6(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    fill_offers(setup)
    monkeypatch.setitem(base.REGISTRY, "local", lambda model: Broken(name=f"local:{model}"))
    result = invoke(setup, "score")
    assert result.exit_code == 6
    assert "match : ÉCHEC" in result.output
    assert score_count(setup) == 0


def test_score_without_database_or_profile_is_refused(setup: Setup) -> None:
    assert invoke(setup, "score").exit_code == 1  # aucune base
    setup["profile"].unlink()
    fill_offers(setup)
    assert invoke(setup, "score").exit_code == 1


def test_explain_shows_the_offer_and_the_score_details(setup: Setup) -> None:
    fill_offers(setup)
    invoke(setup, "score")
    result = invoke(setup, "explain", "adzuna:A")
    assert result.exit_code == 0, result.output
    assert "score hybride :" in result.output
    assert "compétences obligatoires" in result.output
    assert "texte du profil le plus proche :" in result.output
    closest = result.output.split("texte du profil le plus proche :")[1].splitlines()[0]
    assert closest.split()[0] in {"summary", "mission", "role"}
    assert "Conception" not in closest  # nature et identifiants, jamais le texte
    excluded = invoke(setup, "explain", "adzuna:D")
    assert excluded.exit_code == 0
    assert "exclue : oui" in excluded.output
    assert "pref:contract" in excluded.output


def test_explain_unknown_or_unscored_offer(setup: Setup) -> None:
    fill_offers(setup)
    assert "offre inconnue" in invoke(setup, "explain", "nope:1").output
    result = invoke(setup, "explain", "adzuna:A")
    assert result.exit_code == 1
    assert "aucun score" in result.output


def test_print_details_of_an_llm_assessment(capsys: pytest.CaptureFixture[str]) -> None:
    details = {
        "assessment": {
            "score": 80,
            "recommendation": "postuler",
            "strengths": ["Python"],
            "gaps": ["AWS"],
            "risks": [],
        },
        "hybrid_score": 71.5,
    }
    match_cli._print_details("évaluation LLM", 80.0, json.dumps(details))
    out = capsys.readouterr().out
    assert "recommandation : postuler" in out
    assert "strengths : Python" in out
    assert "score hybride d'origine : 71.5" in out


def test_if_enabled_scores_like_the_plain_command_when_match_is_enabled(setup: Setup) -> None:
    fill_offers(setup)
    result = invoke(setup, "score", "--if-enabled")
    assert result.exit_code == 0, result.output
    assert "à scorer=4 scorées=4" in result.output


def test_if_enabled_does_nothing_when_match_is_disabled_or_absent(setup: Setup) -> None:
    fill_offers(setup)
    config = setup["config"]
    text = config.read_text()
    config.write_text(text.replace("enabled: true", "enabled: false"))
    off = invoke(setup, "score", "--if-enabled")
    assert off.exit_code == 0 and "match : désactivé, rien à scorer" in off.output
    assert score_count(setup) == 0
    config.write_text(text[: text.index("match:")])  # section absente
    absent = invoke(setup, "score", "--if-enabled")
    assert absent.exit_code == 0 and "désactivé" in absent.output
    # sans l'option, une section absente reste une erreur de configuration
    assert invoke(setup, "score").exit_code == 1


def test_if_enabled_still_reports_an_invalid_configuration(setup: Setup) -> None:
    setup["config"].write_text("searches: []\nclé_inconnue: 1\n")
    assert invoke(setup, "score", "--if-enabled").exit_code == 1

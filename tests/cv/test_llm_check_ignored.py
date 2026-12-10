"""`cv.verify.llm_check` n'est pas implémenté : l'option est signalée, jamais silencieuse."""

from pathlib import Path

import pytest

from tests.cv.make_helpers import invoke, prepare_environment, runner
from tests.cv.test_context_make import uid_of
from vigie.radar.cli import root

MESSAGE = "contrôle LLM optionnel non implémenté, option ignorée"
LLM = "  llm: { enabled: true, model: fournisseur/modele }\n"


def test_check_and_make_say_the_option_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "cle-fictive")
    env = prepare_environment(
        tmp_path, monkeypatch, cv_extra=LLM + "  verify: { llm_check: true }\n"
    )
    checked = runner.invoke(root, ["cv", "check", "--config", str(env["config"])])
    assert checked.exit_code == 0, checked.output
    assert MESSAGE in checked.output
    made = invoke(env, "make", uid_of(env), "--no-llm")
    assert made.exit_code == 0, made.output
    assert MESSAGE in made.output


def test_no_message_when_the_option_is_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = prepare_environment(tmp_path, monkeypatch)
    assert (
        MESSAGE not in runner.invoke(root, ["cv", "check", "--config", str(env["config"])]).output
    )
    assert MESSAGE not in invoke(env, "make", uid_of(env), "--no-llm").output

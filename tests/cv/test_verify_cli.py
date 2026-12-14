import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.cv.make_helpers import CV_RELEVANCE
from tests.cv.verify_helpers import CV, EXAMPLE_CV, pick
from tests.match.helpers import example_cv
from tests.radar.factories import NOW, make_offer
from vigie.radar.cli import root
from vigie.radar.store import Store

runner = CliRunner()
SEARCHES = "searches:\n  - { name: s, keywords: [a], departments: ['69'] }\n"
EXAMPLE_PROFILE = EXAMPLE_CV.parent / "profile.example.yaml"


XP_TEXT = "12 ans en développement d'applications de données testées et monitorées en production."


def base_draft(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "offer_uid": "uid-1",
        "cv_hash": CV.cv_hash,
        "language": "fr",
        "headline": "Ingénieur IA",
        "summary": [{"text": "Ingénieur data et IA.", "sources": ["sum.1"]}],
        "experience": [
            {
                "text": XP_TEXT,
                "sources": ["xp.prod"],
            }
        ],
        "education": ["edu.1", "edu.2"],
        "certifications": ["cert.1"],
        "highlights": {"jobs": [], "terms": []},
        "skills": [],
        "layout": "chronological",
        "key_achievements": [],
        "achievements": [pick("ach.alpha-rag")],
        "letter": [],
        "gaps": [],
        "rationale": "",
    }
    return data | changes


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    monkeypatch.delenv("VIGIE_STATE_BUCKET", raising=False)
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "radar.yaml"
    config.write_text(
        SEARCHES
        + f"match:\n  enabled: true\n  profile: {EXAMPLE_PROFILE}\n"
        + "  embeddings: {provider: local, model: m}\n"
        + CV_RELEVANCE
        + f"  enabled: true\n  source: {EXAMPLE_CV}\n  key_max: 2\n"
        + "  letter: {max_words: 60}\n",
        encoding="utf-8",
    )
    db = tmp_path / "radar.db"
    with Store.open(db) as store:
        offer = make_offer(title="Ingénieur IA", company="Acme Robotics", location_label="Lyon")
        store.insert_offer(offer, NOW)
        setup_uid = offer.uid
    return {"config": config, "db": db, "dir": tmp_path, "uid": Path(setup_uid)}


def run(setup: dict[str, Path], data: dict[str, Any] | str) -> Any:
    path = setup["dir"] / "brouillon.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    args = ["cv", "verify", str(path), "--config", str(setup["config"]), "--db", str(setup["db"])]
    return runner.invoke(root, args)


def test_clean_draft_exits_zero(setup: dict[str, Path]) -> None:
    result = run(setup, base_draft())
    assert result.exit_code == 0, result.output
    assert "0 rejet(s)" in result.output


def test_rejections_exit_six_and_list_path_control_element(setup: dict[str, Path]) -> None:
    draft = base_draft(achievements=[pick("ach.alpha-rag", summary="Moteur RAG, 7 clients.")])
    result = run(setup, draft)
    assert result.exit_code == 6
    assert "1 rejet(s)" in result.output
    assert "achievements[0].summary | Chiffres | 7" in result.output
    assert "clients" not in result.output  # jamais la phrase


def test_config_key_max_and_letter_limit_are_applied(setup: dict[str, Path]) -> None:
    keys = [pick(s) for s in ("ach.alpha-rag", "ach.exemple-team", "ach.vigie")]
    result = run(setup, base_draft(layout="key_first", key_achievements=keys, achievements=[]))
    assert result.exit_code == 6 and "3 > 2" in result.output


def test_letter_reads_the_offer_from_the_database(setup: dict[str, Path]) -> None:
    uid = str(setup["uid"])
    para = {"text": "Le poste chez Acme Robotics à Lyon m'intéresse.", "sources": ["offer"]}
    assert run(setup, base_draft(offer_uid=uid, letter=[para])).exit_code == 0
    other = {"text": "Le poste chez Globex m'intéresse.", "sources": ["offer"]}
    result = run(setup, base_draft(offer_uid=uid, letter=[other]))
    assert result.exit_code == 6 and "letter[0].text | Entités | Globex" in result.output


def test_letter_with_unknown_offer_is_an_error(setup: dict[str, Path]) -> None:
    para = {"text": "Bonjour.", "sources": ["offer"]}
    result = run(setup, base_draft(offer_uid="inconnue", letter=[para]))
    assert result.exit_code == 1 and "introuvable" in result.output


def test_database_is_not_read_without_a_letter(setup: dict[str, Path]) -> None:
    setup["db"].unlink()
    assert run(setup, base_draft()).exit_code == 0


def test_profile_skills_complete_the_vocabulary(setup: dict[str, Path]) -> None:
    from vigie.match.profile import load_profile_file  # noqa: PLC0415

    profile = load_profile_file(EXAMPLE_PROFILE, example_cv())
    skill = next(s for s in profile.skills.must_have if s not in {"python"})
    text = f"Moteur RAG avec {skill}."
    draft = base_draft(achievements=[pick("ach.alpha-rag", summary=text)])
    result = run(setup, draft)
    assert result.exit_code == 6 and f"Compétences | {skill}" in result.output


def test_unreadable_profile_is_reported_but_not_fatal(setup: dict[str, Path]) -> None:
    setup["config"].write_text(
        setup["config"].read_text().replace(str(EXAMPLE_PROFILE), str(setup["dir"] / "absent"))
    )
    result = run(setup, base_draft())
    assert result.exit_code == 0 and "profil non lu" in result.output


@pytest.mark.parametrize(
    "data, message",
    [
        ("{", "JSON invalide"),
        ('{"offer_uid": "x"}', "Brouillon invalide"),
        (base_draft(cv_hash="0" * 64), "cv_hash"),
        (base_draft(identity={"name": "x"}), "identity"),
    ],
)
def test_invalid_draft_exits_one(setup: dict[str, Path], data: Any, message: str) -> None:
    result = run(setup, data)
    assert result.exit_code == 1 and message in result.output


def test_missing_cv_section_or_files(setup: dict[str, Path], tmp_path: Path) -> None:
    path = setup["dir"] / "brouillon.json"
    path.write_text(json.dumps(base_draft()), encoding="utf-8")
    no_cv = tmp_path / "no-cv.yaml"
    no_cv.write_text(SEARCHES, encoding="utf-8")
    result = runner.invoke(root, ["cv", "verify", str(path), "--config", str(no_cv)])
    assert result.exit_code == 1 and "section cv absente" in result.output
    result = runner.invoke(root, ["cv", "verify", str(path), "--config", str(tmp_path / "x.yaml")])
    assert result.exit_code == 1
    result = runner.invoke(
        root, ["cv", "verify", str(tmp_path / "absent.json"), "--config", str(setup["config"])]
    )
    assert result.exit_code == 1 and "illisible" in result.output
    setup["config"].write_text(
        setup["config"].read_text().replace(str(EXAMPLE_CV), str(tmp_path / "absent.yaml"))
    )
    assert (
        runner.invoke(root, ["cv", "verify", str(path), "--config", str(setup["config"])]).exit_code
        == 1
    )

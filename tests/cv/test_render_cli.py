import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.cv.make_helpers import CV_RELEVANCE
from tests.cv.verify_helpers import CV, EXAMPLE_CV, pick
from tests.radar.factories import NOW, make_offer
from vigie.cv.cli import drafting as cv_cli
from vigie.cv.render import RenderError
from vigie.radar.cli import root
from vigie.radar.store import Store

runner = CliRunner()
SEARCHES = "searches:\n  - { name: s, keywords: [a], departments: ['69'] }\n"
ALL_IDS = [item.id for item in CV.achievements]


XP_TEXT = "12 ans en développement d'applications de données testées et monitorées en production."


def draft_data(**changes: Any) -> dict[str, Any]:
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
        "highlights": {"jobs": ["job.freelance"], "terms": ["santé"]},
        "skills": [{"group": "IA", "items": ["rag"]}],
        "layout": "chronological",
        "key_achievements": [],
        "achievements": [pick("ach.alpha-rag")],
        "letter": [],
        "gaps": [],
        "rationale": "Mise en avant du RAG.",
    }
    return data | changes


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    monkeypatch.delenv("VIGIE_STATE_BUCKET", raising=False)
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "radar.yaml"
    config.write_text(
        SEARCHES
        + CV_RELEVANCE
        + f"  enabled: true\n  source: {EXAMPLE_CV}\n  order: oldest_first\n",
        encoding="utf-8",
    )
    db = tmp_path / "radar.db"
    with Store.open(db) as store:
        offer = make_offer(title="Ingénieur IA", company="Acme Robotics", location_label="Lyon")
        store.insert_offer(offer, NOW)
    return {"config": config, "db": db, "dir": tmp_path, "uid": Path(offer.uid)}


def run(setup: dict[str, Path], data: dict[str, Any], *extra: str) -> Any:
    path = setup["dir"] / "brouillon.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    args = ["cv", "render", str(path), "--config", str(setup["config"]), *extra]
    return runner.invoke(root, args)


def test_render_writes_four_private_files_and_prints_counters_only(
    setup: dict[str, Path],
) -> None:
    result = run(setup, draft_data(offer_uid=str(setup["uid"])), "--db", str(setup["db"]))
    assert result.exit_code == 0, result.output
    out = setup["dir"] / "out" / "cv"
    names = sorted(p.name for p in out.iterdir() if p.name != "lines-cache.json")
    stem = next(n[:-4] for n in names if n.startswith("cv-") and n.endswith(".pdf"))
    assert stem.startswith("cv-acme-robotics-") and len(stem) == len("cv-acme-robotics-2026-12-07")
    assert names == sorted(["brouillon.json", "rapport.json", f"{stem}.pdf", f"{stem}.md"])
    for path in out.iterdir():  # le cache des mesures aussi
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert (out / f"{stem}.pdf").read_bytes().startswith(b"%PDF")
    report = json.loads((out / "rapport.json").read_text(encoding="utf-8"))
    assert report["rationale"] == "Mise en avant du RAG." and report["layout_rejections"] == 0
    assert json.loads((out / "brouillon.json").read_text(encoding="utf-8"))["offer_uid"]
    assert "CV rendu : 2 pages, 1 accomplissement(s) (chronological)" in result.output
    assert "0 rejet(s) ou retrait(s), 4 fichier(s) écrits" in result.output
    for private in ("Acme", "Camille", "RAG", "Alpha"):
        assert private not in result.output


def test_render_without_database_names_the_files_after_the_offer_uid(
    setup: dict[str, Path],
) -> None:
    result = run(setup, draft_data())
    assert result.exit_code == 0, result.output
    assert any(p.name.startswith("cv-uid-1-") for p in (setup["dir"] / "out" / "cv").iterdir())


def test_render_is_fail_closed_and_exits_zero_with_rejections(setup: dict[str, Path]) -> None:
    data = draft_data(achievements=[pick("ach.alpha-rag", summary="Moteur sur 99 documents.")])
    result = run(setup, data, "--output", str(setup["dir"] / "sortie"))
    assert result.exit_code == 6, result.output  # CV produit, avec une substitution
    assert "1 rejet(s) ou retrait(s)" in result.output
    report = json.loads((setup["dir"] / "sortie" / "rapport.json").read_text(encoding="utf-8"))
    assert report["rejections"] == [
        {"path": "achievements[0].summary", "control": "Chiffres", "element": "99"}
    ]
    assert report["reformulations"]["replaced_by_source"] == 1
    assert "99" not in (next((setup["dir"] / "sortie").glob("*.md"))).read_text(encoding="utf-8")


def test_render_reports_removed_achievements(setup: dict[str, Path]) -> None:
    data = draft_data(achievements=[pick(i) for i in ALL_IDS])
    result = run(setup, data)
    assert result.exit_code == 6, result.output  # retraits pour débordement
    report = json.loads((setup["dir"] / "out" / "cv" / "rapport.json").read_text(encoding="utf-8"))
    assert report["layout_rejections"] >= 1
    assert {r["control"] for r in report["rejections"]} == {"Mise en page"}
    ids = [a["id"] for a in report["achievements"]]
    starts = {item.id: item.start for item in CV.achievements}
    assert [starts[i] for i in ids] == sorted(starts[i] for i in ids)  # oldest_first (cv.order)


def test_render_refuses_a_draft_of_another_cv_version(setup: dict[str, Path]) -> None:
    result = run(setup, draft_data(cv_hash="0" * 64))
    assert result.exit_code == 1 and "cv_hash" in result.output
    assert not (setup["dir"] / "out").exists()


def test_render_unknown_offer_with_database(setup: dict[str, Path]) -> None:
    result = run(setup, draft_data(offer_uid="inconnue"), "--db", str(setup["db"]))
    assert result.exit_code == 1 and "offre du brouillon introuvable" in result.output


def test_render_needs_the_cv_section(setup: dict[str, Path]) -> None:
    setup["config"].write_text(SEARCHES, encoding="utf-8")
    result = run(setup, draft_data())
    assert result.exit_code == 1 and "section cv absente" in result.output


def test_render_error_and_write_error_exit_one(
    setup: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    (setup["dir"] / "out").write_text("un fichier, pas un dossier", encoding="utf-8")
    result = run(setup, draft_data())
    assert result.exit_code == 1 and "Écriture impossible" in result.output

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RenderError("compilation Typst impossible (gabarit ou données invalides)")

    monkeypatch.setattr(cv_cli, "render_draft", broken)
    (setup["dir"] / "out").unlink()
    result = run(setup, draft_data(), "--output", str(setup["dir"] / "sortie"))
    assert result.exit_code == 7 and "compilation Typst impossible" in result.output
    assert not (setup["dir"] / "sortie").exists()


# --- codes de sortie de `render` et `verify` (spec 1.2) ----------------------------------------


def verify(setup: dict[str, Path], data: dict[str, Any], *extra: str) -> Any:
    path = setup["dir"] / "brouillon.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    args = ["cv", "verify", str(path), "--config", str(setup["config"]), *extra]
    return runner.invoke(root, args)


def overflowing() -> dict[str, Any]:
    return draft_data(achievements=[pick(i) for i in ALL_IDS])


def test_render_exit_codes(setup: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(setup, draft_data()).exit_code == 0  # aucune substitution
    assert run(setup, overflowing()).exit_code == 6  # retraits pour débordement
    assert run(setup, draft_data(cv_hash="0" * 64)).exit_code == 1  # brouillon invalide
    assert run(setup, "pas du json").exit_code == 1  # type: ignore[arg-type]
    monkeypatch.setattr(
        "vigie.cv.draft_render.query_marks", lambda inputs: (_ for _ in ()).throw(RenderError("x"))
    )
    assert run(setup, draft_data(), "--output", str(setup["dir"] / "vide")).exit_code == 7
    assert not (setup["dir"] / "vide").exists()  # ni fichier pour 1 ni pour 7


def test_verify_checks_the_layout_in_memory_and_writes_nothing(setup: dict[str, Path]) -> None:
    clean = verify(setup, draft_data())
    assert clean.exit_code == 0 and "0 rejet(s)" in clean.output
    over = verify(setup, overflowing())
    assert over.exit_code == 6, over.output
    line = next(row for row in over.output.splitlines() if "Mise en page" in row)
    path, control, element = (part.strip() for part in line.split("|"))
    assert (path, control) == ("achievements", "Mise en page")
    assert element.endswith("ligne(s) en trop") and int(element.split()[0]) >= 1
    skipped = verify(setup, overflowing(), "--no-layout")
    assert skipped.exit_code == 0 and "0 rejet(s)" in skipped.output
    assert not (setup["dir"] / "out").exists()  # rien d'écrit, pas même le cache


def test_verify_reports_a_page1_overflow(setup: dict[str, Path]) -> None:
    huge = " ".join(["Ingénieur data et IA."] * 500)
    result = verify(setup, draft_data(summary=[{"text": huge, "sources": ["sum.1"]}]))
    assert result.exit_code == 6
    assert "page1 | Mise en page | déborde" in result.output


def test_verify_exit_codes_one_and_seven(
    setup: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert verify(setup, draft_data(cv_hash="0" * 64)).exit_code == 1
    monkeypatch.setattr(
        "vigie.cv.draft_render.query_marks", lambda inputs: (_ for _ in ()).throw(RenderError("x"))
    )
    result = verify(setup, draft_data())
    assert result.exit_code == 7
    assert verify(setup, draft_data(), "--no-layout").exit_code == 0  # sans composition

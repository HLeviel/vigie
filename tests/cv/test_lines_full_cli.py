import csv
import os
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from vigie.radar.cli import root

EXAMPLE_CV = Path(__file__).parents[2] / "config" / "cv.example.yaml"
runner = CliRunner()
SEARCHES = "searches:\n  - { name: s, keywords: [a], departments: ['69'] }\n"


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)  # le cache et `out/cv` sont relatifs au dossier courant
    path = tmp_path / "radar.yaml"
    path.write_text(
        SEARCHES + f"cv:\n  relevance:\n    provider: embeddings\n  source: {EXAMPLE_CV}\n",
        encoding="utf-8",
    )
    return path


def test_lines_prints_budget_table_and_cache_counters(config: Path, tmp_path: Path) -> None:
    first = runner.invoke(root, ["cv", "lines", "--config", str(config)])
    assert first.exit_code == 0, first.output
    assert "page 2 : " in first.output and "lignes disponibles" in first.output
    assert "espacement entre blocs : 8.0 pt" in first.output
    assert "id | emploi | dates | lignes" in first.output
    assert "ach.alpha-rag | job.freelance | févr. 2024 à sept. 2024 | 4" in first.output
    assert "17 accomplissement(s) (mesurés : 17, en cache : 0)" in first.output
    assert "Moteur de recherche documentaire" not in first.output  # pas de titre
    assert (tmp_path / "out" / "cv" / "lines-cache.json").exists()
    second = runner.invoke(root, ["cv", "lines", "--config", str(config)])
    assert "(mesurés : 0, en cache : 17)" in second.output


def test_lines_language_option(config: Path) -> None:
    result = runner.invoke(root, ["cv", "lines", "--config", str(config), "--lang", "en"])
    assert result.exit_code == 0 and "Feb 2024 to Sep 2024" in result.output
    bad = runner.invoke(root, ["cv", "lines", "--config", str(config), "--lang", "de"])
    assert bad.exit_code == 2


def test_full_writes_pdf_and_csv_privately(config: Path, tmp_path: Path) -> None:
    result = runner.invoke(root, ["cv", "full", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert "17 accomplissement(s)" in result.output
    pdf = tmp_path / "out" / "cv" / "cv-complet-fr.pdf"
    table = tmp_path / "out" / "cv" / "lignes-fr.csv"
    assert pdf.read_bytes().startswith(b"%PDF")
    rows = list(csv.DictReader(table.read_text(encoding="utf-8").splitlines()))
    assert len(rows) == 17 and rows[0]["id"] == "ach.alpha-rag" and rows[0]["lines"] == "4"
    assert set(rows[0]) == {"id", "job", "start", "end", "lines", "lang"}
    assert (rows[0]["end"], rows[-1]["end"], rows[-2]["start"]) == ("2024-09", "2012-01", "2013-09")
    for path in (pdf, table):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert "Camille" not in result.output


def test_full_in_english_with_custom_output(config: Path, tmp_path: Path) -> None:
    target = tmp_path / "sortie"
    args = ["cv", "full", "--config", str(config), "--lang", "en", "--output", str(target)]
    assert runner.invoke(root, args).exit_code == 0
    assert (target / "cv-complet-en.pdf").exists() and (target / "lignes-en.csv").exists()


def test_full_refuses_a_page_1_that_overflows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    long = EXAMPLE_CV.read_text().replace(
        "15 ans d'expérience en production.", "Intro. " + "Très long. " * 800
    )
    (tmp_path / "cv.yaml").write_text(long, encoding="utf-8")
    path = tmp_path / "radar.yaml"
    path.write_text(
        SEARCHES
        + f"cv:\n  relevance:\n    provider: embeddings\n  source: {tmp_path / 'cv.yaml'}\n",
        encoding="utf-8",
    )
    result = runner.invoke(root, ["cv", "full", "--config", str(path)])
    assert result.exit_code == 1 and "page 1 : déborde" in result.output
    assert not (tmp_path / "out").exists()


def test_commands_fail_cleanly_without_config_or_cv(tmp_path: Path) -> None:
    for command in ("lines", "full"):
        result = runner.invoke(root, ["cv", command, "--config", str(tmp_path / "x.yaml")])
        assert result.exit_code == 1
    path = tmp_path / "radar.yaml"
    path.write_text(SEARCHES, encoding="utf-8")
    result = runner.invoke(root, ["cv", "lines", "--config", str(path)])
    assert result.exit_code == 1 and "section cv absente" in result.output
    path.write_text(
        SEARCHES
        + f"cv:\n  relevance:\n    provider: embeddings\n  source: {tmp_path / 'absent.yaml'}\n",
        encoding="utf-8",
    )
    result = runner.invoke(root, ["cv", "full", "--config", str(path)])
    assert result.exit_code == 1 and "illisible" in result.output


def test_full_reports_unwritable_output(config: Path, tmp_path: Path) -> None:
    blocker = tmp_path / "bloque"
    blocker.write_text("x", encoding="utf-8")
    result = runner.invoke(root, ["cv", "full", "--config", str(config), "--output", str(blocker)])
    assert result.exit_code == 1 and "Écriture impossible" in result.output


def test_typst_failures_are_reported_without_traceback(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vigie.cv.cli import checking, common, layout  # noqa: PLC0415
    from vigie.cv.render import RenderError  # noqa: PLC0415

    def broken(*_args: object, **_kwargs: object) -> object:
        raise RenderError("compilation Typst impossible (gabarit ou données invalides)")

    monkeypatch.setattr(common, "measure", broken)
    result = runner.invoke(root, ["cv", "lines", "--config", str(config)])
    assert result.exit_code == 1 and "compilation Typst impossible" in result.output
    monkeypatch.setattr(layout, "full_cv_pdf", broken)
    result = runner.invoke(root, ["cv", "full", "--config", str(config)])
    assert result.exit_code == 1 and "compilation Typst impossible" in result.output
    monkeypatch.setattr(checking, "page1_fits", broken)
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 1 and "compilation Typst impossible" in result.output

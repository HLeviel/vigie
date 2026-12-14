"""Thème du gabarit livré (étape 7 quater a) : schéma, polices, rendu, mesure et dates."""

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pypdf import PdfReader
from typer.testing import CliRunner

from tests.cv.verify_helpers import CV, EXAMPLE_CV, draft
from vigie.cv import theme as theme_module
from vigie.cv.config import CvConfig
from vigie.cv.draft_render import render_draft
from vigie.cv.measure import LinesCache, measure
from vigie.cv.render import (
    achievement_dates,
    full_cv_pdf,
    labels_for,
    page1_fits,
    period,
    template_version,
)
from vigie.cv.theme import (
    CvTheme,
    RenderSettings,
    ThemeError,
    available_families,
    configure,
    fingerprint,
    font_paths,
    using,
    validate,
)
from vigie.radar.cli import root

runner = CliRunner()
SEARCHES = "searches:\n  - { name: s, keywords: [a], departments: ['69'] }\n"


@pytest.fixture(autouse=True)
def default_settings() -> Iterator[None]:
    with using(RenderSettings(CvTheme())):
        yield


def themed(**changes: Any) -> RenderSettings:
    return validate(CvTheme.model_validate(changes), None)


def fonts_of(pdf: bytes) -> set[str]:
    reader = PdfReader(io.BytesIO(pdf))
    return {
        str(font.get_object().get("/BaseFont"))
        for page in reader.pages
        for font in page["/Resources"]["/Font"].values()
    }


# --- schéma --------------------------------------------------------------------------------------


def test_the_default_theme_is_the_shipped_template() -> None:
    theme = CvTheme()
    assert (theme.font, theme.heading_font, theme.size_pt, theme.accent) == (
        "Libertinus Serif",
        None,
        10,
        "#000000",
    )
    assert theme.margins_mm.model_dump() == {"x": 18, "y": 14}
    assert theme.spacing.model_dump() == {
        "block_pt": 8,
        "part_pt": 5.5,
        "section_above_pt": 9,
        "section_below_pt": 4,
    }
    assert CvConfig().theme == theme and CvConfig().fonts_dir is None


@pytest.mark.parametrize(
    "bad",
    [
        {"size_pt": 8},
        {"size_pt": 12},
        {"accent": "red"},
        {"accent": "#12345"},
        {"margins_mm": {"x": 5}},
        {"margins_mm": {"y": 40}},
        {"margins_mm": {"z": 1}},
        {"spacing": {"block_pt": -1}},
        {"spacing": {"part_pt": 99}},
        {"font": ""},
        {"police": "x"},
        {"section_titles": {"fr": {"inconnu": "X"}}},
        {"section_titles": {"en": {"career": "  "}}},
    ],
)
def test_out_of_range_or_unknown_theme_keys_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CvTheme.model_validate(bad)


def test_section_titles_are_cleaned_and_the_config_carries_the_theme() -> None:
    config = CvConfig.model_validate(
        {
            "theme": {"section_titles": {"fr": {"career": "  Mon  parcours "}}},
            "fonts_dir": "polices",
        }
    )
    assert config.theme.section_titles.fr == {"career": "Mon parcours"}
    assert config.fonts_dir == Path("polices")
    with pytest.raises(ValidationError):
        CvConfig.model_validate({"theme": {"couleur": "#000000"}})


# --- polices -------------------------------------------------------------------------------------


def test_fonts_shipped_by_typst_are_accepted_and_others_are_refused_by_name(tmp_path: Path) -> None:
    assert "Libertinus Serif" in available_families(None)
    validate(CvTheme(font="New Computer Modern", heading_font="DejaVu Sans Mono"), None)
    with pytest.raises(ThemeError, match="police introuvable : Arial") as caught:
        validate(CvTheme(font="Arial"), None)
    assert "Libertinus Serif" in str(caught.value)
    with pytest.raises(ThemeError, match="police introuvable : Inconnue"):
        validate(CvTheme(heading_font="Inconnue"), None)
    with pytest.raises(ThemeError, match="dossier introuvable"):
        validate(CvTheme(), tmp_path / "absent")
    assert validate(CvTheme(), tmp_path).fonts_dir == tmp_path
    assert font_paths(RenderSettings(CvTheme(), tmp_path)) == [tmp_path] and font_paths() == []


def test_configure_sets_the_active_settings_and_using_restores_them() -> None:
    before = theme_module.current()
    configure(CvTheme(size_pt=9), None)
    assert theme_module.current().theme.size_pt == 9
    with using(before):
        assert theme_module.current() is before
    assert theme_module.current().theme.size_pt == 9


def test_the_fingerprint_changes_with_template_theme_and_font_files(tmp_path: Path) -> None:
    base = fingerprint(b"gabarit", RenderSettings(CvTheme()))
    assert base == fingerprint(b"gabarit", RenderSettings(CvTheme()))
    assert base != fingerprint(b"autre", RenderSettings(CvTheme()))
    assert base != fingerprint(b"gabarit", RenderSettings(CvTheme(accent="#112233")))
    empty = RenderSettings(CvTheme(), tmp_path)
    with_font = fingerprint(b"gabarit", empty)
    (tmp_path / "a.ttf").write_bytes(b"un")
    (tmp_path / "notes.txt").write_text("ignoré")
    added = fingerprint(b"gabarit", empty)
    (tmp_path / "a.ttf").write_bytes(b"deux")
    assert len({with_font, added, fingerprint(b"gabarit", empty)}) == 3
    assert template_version() == fingerprint(
        (Path(theme_module.__file__).parent / "templates" / "cv.typ").read_bytes()
    )


# --- rendu ---------------------------------------------------------------------------------------


def test_the_font_the_accent_and_the_size_reach_the_pdf() -> None:
    plain = full_cv_pdf(CV, "fr")
    assert all("Libertinus" in name for name in fonts_of(plain))
    with using(themed(font="New Computer Modern", heading_font="DejaVu Sans Mono")):
        custom = full_cv_pdf(CV, "fr")
    names = " ".join(fonts_of(custom))
    assert "NewCM" in names and "DejaVu" in names and "Libertinus" not in names


def test_the_accent_colours_the_headings_and_the_size_changes_the_layout() -> None:
    def stream(pdf: bytes) -> str:
        return PdfReader(io.BytesIO(pdf)).pages[0].get_contents().get_data().decode("latin-1")

    plain = full_cv_pdf(CV, "fr")
    with using(themed(accent="#FF0000", size_pt=11)):
        custom = full_cv_pdf(CV, "fr")
    assert "1 0 0 SCN" in stream(custom) and "1 0 0 SCN" not in stream(plain)
    assert stream(custom) != stream(plain)


def test_margins_and_spacing_change_the_measured_budget() -> None:
    plain = measure(CV, "fr", LinesCache(None)).budget
    with using(themed(margins_mm={"x": 18, "y": 20}, spacing={"block_pt": 12})):
        custom = measure(CV, "fr", LinesCache(None)).budget
    assert custom.body_pt == pytest.approx(plain.body_pt - 12 * 72 / 25.4)
    assert (plain.gap_pt, custom.gap_pt) == (8, 12)


def test_the_measure_cache_is_keyed_on_the_theme(tmp_path: Path) -> None:
    cache = LinesCache(tmp_path / "lignes.json")
    first = measure(CV, "fr", cache).heights
    cache.save()
    with using(themed(size_pt=11)):
        bigger = measure(CV, "fr", LinesCache(tmp_path / "lignes.json")).heights
    assert any(bigger[key] != first[key] for key in first)
    assert measure(CV, "fr", LinesCache(tmp_path / "lignes.json")).heights == first


def test_section_titles_are_overridden_in_the_pdf_and_the_markdown_only() -> None:
    settings = themed(section_titles={"fr": {"career": "Mon parcours"}, "en": {}})
    with using(settings):
        assert labels_for("fr")["career"] == "Mon parcours"
        assert labels_for("en")["career"] == "Career"
        pdf = full_cv_pdf(CV, "fr")
        rendered = render_draft(draft(), CV, [])
        # les formats de date restent ceux du code
        assert period("2024-02", None, "fr") == "févr. 2024 à aujourd'hui"
    text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert "MON PARCOURS" in text and "PARCOURS" not in text.replace("MON PARCOURS", "")
    assert "## Mon parcours" in rendered.markdown
    assert labels_for("fr")["career"] == "Parcours"


def test_the_letter_uses_the_theme_font() -> None:
    from datetime import date

    from vigie.cv.letter import letter_pdf
    from vigie.cv.schema import LetterParagraph
    from vigie.cv.verify import OfferInfo

    paragraphs = [LetterParagraph(text="Bonjour.", sources=["offer"])]
    offer = OfferInfo("Titre", "Société", None)
    with using(themed(font="New Computer Modern")):
        pdf = letter_pdf(CV, "fr", paragraphs, offer, date(2026, 12, 10))
    assert "NewCM" in " ".join(fonts_of(pdf))
    assert page1_fits(CV, "fr")


# --- format des dates (spec 1.7, section 8) ------------------------------------------------------


def test_dates_are_abbreviated_month_and_year_everywhere() -> None:
    assert period("2024-01", "2025-03", "fr") == "janv. 2024 à mars 2025"
    assert period("2024-01", "2025-03", "en") == "Jan 2024 to Mar 2025"
    assert period("2024-01", None, "fr") == "janv. 2024 à aujourd'hui"
    assert period("2024-01", None, "en") == "Jan 2024 to present"
    assert period("1970-01", "2025-03", "fr") == "jusqu'en mars 2025"
    assert period("1970-01", "2025-03", "en") == "until Mar 2025"
    assert achievement_dates("2024-09", "2024-12", "fr") == period("2024-09", "2024-12", "fr")


# --- commande ------------------------------------------------------------------------------------


def run_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cv_extra: str, *args: str) -> Any:
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "radar.yaml"
    config.write_text(
        SEARCHES
        + f"cv:\n  relevance:\n    provider: embeddings\n  source: {EXAMPLE_CV}\n{cv_extra}",
        encoding="utf-8",
    )
    return runner.invoke(root, ["cv", *args, "--config", str(config)])


def test_check_and_full_apply_the_configured_theme(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = (
        "  theme:\n    font: New Computer Modern\n"
        "    section_titles: { fr: { career: Mon parcours } }\n"
    )
    out = tmp_path / "complet"
    full = run_cli(tmp_path, monkeypatch, extra, "full", "--lang", "fr", "--output", str(out))
    assert full.exit_code == 0, full.output
    pdf = next(out.glob("*.pdf")).read_bytes()
    assert "NewCM" in " ".join(fonts_of(pdf))
    assert "MON PARCOURS" in PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert run_cli(tmp_path, monkeypatch, extra, "check").exit_code == 0


def test_a_missing_font_stops_every_command_with_a_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = "  theme: { font: 'Police Absente' }\n"
    for command in ("check", "lines", "full"):
        result = run_cli(tmp_path, monkeypatch, extra, command)
        assert result.exit_code == 1 and "police introuvable : Police Absente" in result.output
    missing = run_cli(tmp_path, monkeypatch, "  fonts_dir: absent\n", "check")
    assert missing.exit_code == 1 and "cv.fonts_dir : dossier introuvable" in missing.output


def test_the_commented_cv_block_of_the_example_configuration_is_valid() -> None:
    from vigie.radar.config import load_config_text

    lines = (EXAMPLE_CV.parent / "radar.example.yaml").read_text().splitlines()
    start = lines.index("# cv:")
    end = lines.index("", start) if "" in lines[start:] else len(lines)
    block = "\n".join(line.removeprefix("# ") for line in lines[start:end])
    match_start = lines.index("# match:")
    match_block = "\n".join(
        line.removeprefix("# ") for line in lines[match_start : lines.index("", match_start)]
    )
    config = load_config_text(SEARCHES + match_block + "\n" + block)
    assert config.cv is not None and config.cv.theme == CvTheme()
    assert config.cv.fonts_dir is None and config.cv.evaluation.models == []

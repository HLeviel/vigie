"""Gabarit complet (étape 7 quater b) : contrat 1, contrôles de `check`, `vigie cv template`."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.cv.make_helpers import CV_RELEVANCE
from tests.cv.verify_helpers import CV, EXAMPLE_CV
from vigie.cv import theme as theme_module
from vigie.cv.config import CvConfig
from vigie.cv.letter import LETTER_TEMPLATE
from vigie.cv.measure import LinesCache, measure
from vigie.cv.render import TEMPLATE, RenderError, compile_pdf, query_marks, template_version
from vigie.cv.template import (
    TemplateError,
    check_cv_template,
    check_letter_template,
    copy_reference,
    example_cv,
    pdf_text,
    text_is_ordered,
)
from vigie.cv.theme import CvTheme, RenderSettings, ThemeError, configure, using, validate
from vigie.radar.cli import root

runner = CliRunner()
SEARCHES = "searches:\n  - { name: s, keywords: [a], departments: ['69'] }\n"
CONTRACT = '#let vigie-template-contract = "1"'


@pytest.fixture(autouse=True)
def default_settings() -> Iterator[None]:
    """La CLI fixe un réglage global : il est remis à zéro après chaque test."""
    with using(RenderSettings(CvTheme())):
        yield


def variant(
    tmp_path: Path, old: str, new: str, name: str = "cv.typ", folder: str = "templates"
) -> Path:
    """Copie du gabarit de référence modifiée ; `old` doit y figurer exactement une fois."""
    source = TEMPLATE.read_text(encoding="utf-8")
    assert source.count(old) == 1, old
    path = tmp_path / folder / name  # dossier dédié : ni configuration ni source dedans
    path.parent.mkdir(exist_ok=True)
    path.write_text(source.replace(old, new), encoding="utf-8")
    return path


def run_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str) -> Any:
    monkeypatch.chdir(tmp_path)
    # La configuration vit hors du dossier des gabarits (sinon refusé : racine Typst).
    config = tmp_path / "config" / "radar.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_text(
        SEARCHES + CV_RELEVANCE + f"  source: {EXAMPLE_CV}\n  language: fr\n{extra}",
        encoding="utf-8",
    )
    return runner.invoke(root, ["cv", "check", "--config", str(config)])


# --- contrat -------------------------------------------------------------------------------------


def test_reference_templates_declare_the_contract() -> None:
    assert CONTRACT in TEMPLATE.read_text(encoding="utf-8")
    assert CONTRACT in LETTER_TEMPLATE.read_text(encoding="utf-8")


def test_example_cv_copy_is_identical_to_the_config_example() -> None:
    assert (
        EXAMPLE_CV.read_bytes()
        == (Path(__file__).parents[2] / "config/cv.example.yaml").read_bytes()
    )
    assert example_cv().identity.name


def test_template_without_declaration_is_refused(tmp_path: Path) -> None:
    path = variant(tmp_path, CONTRACT, "// pas de déclaration")
    with pytest.raises(ThemeError, match="déclaration absente.*contrat attendu : 1"):
        validate(CvTheme(), None, path)


def test_template_with_wrong_version_names_the_expected_one(tmp_path: Path) -> None:
    path = variant(tmp_path, CONTRACT, '#let vigie-template-contract = "2"')
    with pytest.raises(ThemeError, match="'2' non pris en charge.*attendu : '1'"):
        validate(CvTheme(), None, None, path)


def test_missing_unreadable_or_wrong_type_template_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ThemeError, match="cv.template : fichier .typ introuvable"):
        validate(CvTheme(), None, tmp_path / "absent.typ")
    wrong = tmp_path / "cv.txt"
    wrong.write_text(CONTRACT, encoding="utf-8")
    with pytest.raises(ThemeError, match="introuvable"):
        validate(CvTheme(), None, wrong)
    binary = tmp_path / "bin.typ"
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ThemeError, match="illisible"):
        validate(CvTheme(), None, binary)


def test_config_accepts_template_paths() -> None:
    cfg = CvConfig.model_validate({"template": "t/cv.typ", "letter_template": "t/letter.typ"})
    assert cfg.template == Path("t/cv.typ")
    assert cfg.letter_template == Path("t/letter.typ")


# --- copie du gabarit de référence ---------------------------------------------------------------


def test_template_command_copies_the_reference_and_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(root, ["cv", "template", "--output", "templates"])
    assert result.exit_code == 0, result.output
    assert "3 fichier(s)" in result.output
    assert (tmp_path / "templates/cv.typ").read_bytes() == TEMPLATE.read_bytes()
    assert (tmp_path / "templates/letter.typ").read_bytes() == LETTER_TEMPLATE.read_bytes()
    assert "vigie-template-contract" in (tmp_path / "templates/README.md").read_text("utf-8")
    again = runner.invoke(root, ["cv", "template", "--output", "templates"])
    assert again.exit_code == 1
    assert "non écrasé" in again.output


def test_template_command_reports_unwritable_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    blocker = tmp_path / "templates"
    blocker.write_text("fichier", encoding="utf-8")
    assert runner.invoke(root, ["cv", "template", "--output", "templates"]).exit_code == 1


def test_copied_reference_passes_check_with_a_style_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_reference(tmp_path / "templates")
    cv_typ = tmp_path / "templates/cv.typ"
    cv_typ.write_text(
        cv_typ.read_text("utf-8").replace("body-size * 1.1", "body-size * 1.3"), encoding="utf-8"
    )
    result = run_check(
        tmp_path,
        monkeypatch,
        "  template: templates/cv.typ\n  letter_template: templates/letter.typ\n",
    )
    assert result.exit_code == 0, result.output
    assert "gabarit complet (fr) : contrat 1, quatre modes conformes" in result.output
    assert "gabarit de lettre (fr) : conforme" in result.output
    assert "avertissement : texte du PDF" not in result.output


def test_default_template_runs_no_template_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = run_check(tmp_path, monkeypatch, "")
    assert result.exit_code == 0, result.output
    assert "gabarit complet" not in result.output


# --- refus, sans repli ---------------------------------------------------------------------------


def refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: Path) -> str:
    result = run_check(tmp_path, monkeypatch, f"  template: templates/{path.name}\n")
    assert result.exit_code == 1, result.output  # aucun repli sur le gabarit livré
    assert "page 1 (fr) : tient" not in result.output
    return str(result.output)


def test_check_refuses_a_template_without_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = variant(tmp_path, CONTRACT, "")
    assert "déclaration absente" in refused(tmp_path, monkeypatch, path)


def test_check_refuses_a_template_missing_a_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = variant(tmp_path, 'data.mode == "draft"', 'data.mode == "autre"')
    assert "mode draft" in refused(tmp_path, monkeypatch, path)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('kind: "page1-end"', 'kind: "autre"', "marque 'page1-end' attendue une fois"),
        ('kind: "placed"', 'kind: "autre"', "marque 'placed' absente"),
        ('kind: "end"', 'kind: "autre"', "marque 'end' attendue une fois"),
        ("pages: counter(page)", "pagez: counter(page)", "marque 'end' sans `pages`"),
        ('kind: "budget"', 'kind: "autre"', "marque 'budget' attendue une fois"),
        ("line-pt: line / 1pt", "ligne-pt: line / 1pt", "marque 'budget' sans `line-pt`"),
        ("height-pt: total", "hauteur-pt: total", "marque 'part' absente ou sans `height-pt`"),
    ],
)
def test_check_refuses_a_template_missing_a_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str, message: str
) -> None:
    assert message in refused(tmp_path, monkeypatch, variant(tmp_path, old, new))


def test_check_refuses_a_template_with_a_malformed_page_mark(tmp_path: Path) -> None:
    path = variant(tmp_path, "page: here().page(),\n    overflow-pt", 'page: "x",\n    overflow-pt')
    with using(RenderSettings(CvTheme(), None, path)):
        with pytest.raises(TemplateError, match="sans numéro de page valide"):
            check_cv_template(example_cv(), "fr", fictive=True)


def test_overflow_pt_is_optional_but_must_be_a_positive_number(tmp_path: Path) -> None:
    absent = variant(tmp_path, "    overflow-pt: calc.max(", "    autre: calc.max(")
    with using(RenderSettings(CvTheme(), None, absent)):
        check_cv_template(example_cv(), "fr", fictive=True)  # facultatif : accepté
    negative = variant(
        tmp_path, "    overflow-pt: calc.max(", "    overflow-pt: -1 + calc.max(", name="neg.typ"
    )
    with using(RenderSettings(CvTheme(), None, negative)):
        with pytest.raises(TemplateError, match="`overflow-pt` invalide"):
            check_cv_template(example_cv(), "fr", fictive=True)


def test_template_cannot_read_outside_its_folder(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    path = variant(
        tmp_path,
        CONTRACT,
        f'{CONTRACT}\n#let secret = read("../secret.txt")',
        folder="gabarits",
    )
    with using(RenderSettings(CvTheme(), None, path)):
        with pytest.raises(TemplateError, match="mode measure"):
            check_cv_template(example_cv(), "fr", fictive=True)


def test_typst_message_is_only_given_for_the_fictive_cv(tmp_path: Path) -> None:
    path = variant(tmp_path, CONTRACT, f'{CONTRACT}\n#let x = read("absent.txt")')
    with using(RenderSettings(CvTheme(), None, path)):
        with pytest.raises(TemplateError) as fictive:
            check_cv_template(example_cv(), "fr", fictive=True)
        with pytest.raises(TemplateError) as real:
            check_cv_template(CV, "fr", fictive=False)
    assert "absent.txt" in str(fictive.value)
    assert "absent.txt" not in str(real.value)


# --- lettre --------------------------------------------------------------------------------------


def test_letter_template_checks(tmp_path: Path) -> None:
    fictive = example_cv()
    letter = LETTER_TEMPLATE.read_text(encoding="utf-8")
    ok = tmp_path / "letter.typ"
    ok.write_text(letter, encoding="utf-8")
    with using(RenderSettings(CvTheme(), None, None, ok)):
        check_letter_template(fictive, "fr")
    broken = tmp_path / "broken.typ"
    broken.write_text(letter.replace("data.salutation", "data.inconnu"), encoding="utf-8")
    with using(RenderSettings(CvTheme(), None, None, broken)):
        with pytest.raises(TemplateError, match="lettre : compilation"):
            check_letter_template(fictive, "fr")
    empty = tmp_path / "empty.typ"
    empty.write_text(f'{CONTRACT}\n#set page(paper: "a4")\n', encoding="utf-8")
    with using(RenderSettings(CvTheme(), None, None, empty)):
        with pytest.raises(TemplateError, match="sans texte"):
            check_letter_template(fictive, "fr")


# --- ATS, cache ----------------------------------------------------------------------------------


def test_unordered_or_empty_pdf_text_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = variant(tmp_path, "[#data.identity.name]", "[X]")
    with using(RenderSettings(CvTheme(), None, path)):
        assert check_cv_template(example_cv(), "fr", fictive=True) is False
    result = run_check(tmp_path, monkeypatch, f"  template: templates/{path.name}\n")
    assert result.exit_code == 0, result.output
    assert "avertissement : texte du PDF (fr) vide ou désordonné" in result.output


def test_pdf_text_helpers() -> None:
    assert pdf_text(b"pas un pdf") == ""
    assert text_is_ordered(CV, "fr", b"pas un pdf") is False


def test_measure_cache_key_follows_the_chosen_template(tmp_path: Path) -> None:
    other = variant(tmp_path, "body-size * 1.1", "body-size * 1.3")
    reference = template_version()
    with using(RenderSettings(CvTheme(), None, other)):
        assert template_version() != reference
        cache = LinesCache(None)
        measure(CV, "fr", cache)
        keys = set(cache.entries)
    cache2 = LinesCache(None)
    measure(CV, "fr", cache2)
    assert keys.isdisjoint(cache2.entries)


def test_configure_keeps_both_template_paths() -> None:
    configure(CvTheme(), None, TEMPLATE, LETTER_TEMPLATE)
    assert theme_module.current().template == TEMPLATE
    assert theme_module.current().letter_template == LETTER_TEMPLATE


def test_render_error_detail_is_optional() -> None:
    with pytest.raises(RenderError, match=r"données invalides\)$"):
        compile_pdf({"data": "{}"})
    with pytest.raises(RenderError, match=r"données invalides\) : "):
        compile_pdf({"data": "{}"}, detail=True)
    with pytest.raises(RenderError, match=r"données invalides\) : "):
        query_marks({"data": "{}"}, detail=True)


def test_copied_templates_are_private_and_a_race_is_reported_as_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat

    from vigie.cv import template as template_module

    written = copy_reference(tmp_path / "templates")
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in written)

    def exists_late(*_: object, **__: object) -> None:
        raise FileExistsError  # fichier apparu entre le contrôle et l'écriture

    monkeypatch.setattr(template_module, "write_private", exists_late)
    with pytest.raises(template_module.TemplateError, match="non écrasé"):
        copy_reference(tmp_path / "other")


def test_lines_cache_file_is_private(tmp_path: Path) -> None:
    import stat

    cache = LinesCache(tmp_path / "out" / "lines-cache.json")
    cache.entries["k"] = {"v": 1}  # type: ignore[assignment]
    cache.save()
    assert stat.S_IMODE((tmp_path / "out" / "lines-cache.json").stat().st_mode) == 0o600


def test_template_compilation_failure_names_the_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from vigie.cv import template as template_module

    def broken(*_: object, **__: object) -> bytes:
        raise RenderError("syntaxe")

    monkeypatch.setattr(template_module, "compile_pdf", broken)
    with pytest.raises(template_module.TemplateError, match="mode page1 : syntaxe"):
        template_module._pdf({}, "page1", False)


# --- racine Typst : le dossier du gabarit ne contient ni la configuration ni cv.source -----------


def test_template_folder_holding_the_config_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    shared = tmp_path / "radar.yaml"  # configuration et gabarit dans le même dossier
    shared.write_text(
        SEARCHES + CV_RELEVANCE + f"  source: {EXAMPLE_CV}\n  language: fr\n  template: cv.typ\n",
        encoding="utf-8",
    )
    (tmp_path / "cv.typ").write_bytes(TEMPLATE.read_bytes())
    result = runner.invoke(root, ["cv", "check", "--config", str(shared)])
    assert result.exit_code == 1
    assert "contient le fichier de configuration" in result.output
    assert "dossier dédié" in result.output and "templates/" in result.output
    assert "page 1 (fr) : tient" not in result.output


def test_template_folder_holding_the_cv_source_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tpl").mkdir()
    (tmp_path / "tpl" / "cv.yaml").write_bytes(EXAMPLE_CV.read_bytes())
    (tmp_path / "tpl" / "cv.typ").write_bytes(TEMPLATE.read_bytes())
    config = tmp_path / "config" / "radar.yaml"
    config.parent.mkdir()
    config.write_text(
        SEARCHES + CV_RELEVANCE + "  source: tpl/cv.yaml\n  language: fr\n  template: tpl/cv.typ\n",
        encoding="utf-8",
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 1 and "contient cv.source" in result.output


def test_letter_template_folder_is_checked_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    letter = tmp_path / "letter.typ"
    letter.write_bytes(LETTER_TEMPLATE.read_bytes())
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "radar.yaml"
    config.write_text(
        SEARCHES
        + CV_RELEVANCE
        + f"  source: {EXAMPLE_CV}\n  language: fr\n  letter_template: letter.typ\n",
        encoding="utf-8",
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 1 and "cv.letter_template : le dossier du gabarit" in result.output


def test_default_config_path_is_protected_without_the_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vigie.cv.theme import check_template_folder

    monkeypatch.chdir(tmp_path)
    with pytest.raises(ThemeError, match="contient la configuration"):
        check_template_folder(
            tmp_path / "t" / "cv.typ",
            "cv.template",
            {"la configuration": tmp_path / "t" / "x.yaml"},
        )
    check_template_folder(None, "cv.template", {"x": tmp_path})  # pas de gabarit : rien à vérifier
    check_template_folder(tmp_path / "t" / "cv.typ", "cv.template", {"x": tmp_path / "x.yaml"})


def test_cv_commands_keep_their_documented_order() -> None:
    from vigie.cv.cli import app

    names = [command.name or command.callback.__name__ for command in app.registered_commands]  # type: ignore[union-attr]
    assert names == [
        "check", "template", "schema", "verify", "render", "context", "draft", "make",
        "lines", "full", "eval", "import",
    ]  # fmt: skip

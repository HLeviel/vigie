"""Agent Skill `vigie-cv` (étape 8, spec cv 10) : format, schéma publié, archive de release et
parcours décrit dans `SKILL.md` exécuté sur le CV fictif."""

import importlib.util
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tests.cv.make_helpers import invoke, prepare_environment
from tests.cv.verify_helpers import draft
from vigie.cv.schema import draft_json_schema_text

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "skills" / "vigie-cv"
RESERVED = ("anthropic", "claude")


def frontmatter() -> dict[str, str]:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert match, "le frontmatter doit ouvrir le fichier"
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(": ")
        fields[key] = value
    return fields


def test_frontmatter_follows_the_official_format() -> None:
    fields = frontmatter()
    assert set(fields) == {"name", "description"}
    name, description = fields["name"], fields["description"]
    assert name == "vigie-cv" and re.fullmatch(r"[a-z0-9-]{1,64}", name)
    assert not any(word in name for word in RESERVED)
    assert 0 < len(description) <= 1024 and "<" not in description and ">" not in description
    assert "À utiliser quand" in description  # dit ce que fait la Skill et quand l'utiliser
    assert name == SKILL.name  # le dossier porte le nom de la Skill


def test_skill_is_short_and_its_links_exist() -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) < 500
    links = re.findall(r"\]\((reference/[^)]+)\)", text)
    assert {"reference/rules.md", "reference/draft.schema.json"} <= set(links)
    assert all((SKILL / link).is_file() for link in links)
    # les quatre commandes du parcours et l'interdiction de lire cv.yaml
    for command in ("vigie cv context", "vigie cv verify", "vigie cv render"):
        assert command in text
    assert "Ne lis jamais `cv.yaml`" in text and "Quatre vérifications au plus" in text


def test_published_schema_is_the_one_exported_by_the_cli() -> None:
    published = (SKILL / "reference" / "draft.schema.json").read_text(encoding="utf-8")
    assert published == draft_json_schema_text()  # à régénérer avec `vigie cv schema --output`


def test_skill_files_hold_no_personal_data() -> None:
    for path in SKILL.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"[\w.]+@[\w.]+\.\w+", text), path.name
            assert "OPENROUTER_API_KEY" not in text


def load_builder() -> Any:
    spec = importlib.util.spec_from_file_location(
        "build_skill_zip", ROOT / "scripts" / "build_skill_zip.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_archive_has_the_skill_folder_at_the_root_and_is_reproducible(tmp_path: Path) -> None:
    builder = load_builder()
    first, second = tmp_path / "a.zip", tmp_path / "b.zip"
    count = builder.build(SKILL, first)
    builder.build(SKILL, second)
    assert first.read_bytes() == second.read_bytes()
    names = zipfile.ZipFile(first).namelist()
    assert len(names) == count and names == sorted(names)
    assert set(names) == {
        "vigie-cv/SKILL.md",
        "vigie-cv/reference/rules.md",
        "vigie-cv/reference/draft.schema.json",
    }


def test_archive_script_main_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    builder = load_builder()
    monkeypatch.chdir(ROOT)
    assert builder.main(["x", str(tmp_path / "s.zip")]) == 0
    assert "3 fichier(s)" in capsys.readouterr().out
    assert builder.main(["x"]) == 2
    assert builder.main(["x", str(tmp_path / "absent" / "s.zip")]) == 1
    monkeypatch.chdir(tmp_path)
    assert builder.main(["x", "s.zip"]) == 1  # SKILL.md absent
    assert "SKILL.md absent" in capsys.readouterr().err
    with pytest.raises(FileNotFoundError):
        builder.build(tmp_path / "vide", tmp_path / "z.zip")


def test_release_workflow_attaches_the_archive() -> None:
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "scripts/build_skill_zip.py vigie-cv-skill.zip" in text
    assert text.count("vigie-cv-skill.zip") == 3  # construction, jointe à l'existante, création


def test_the_steps_of_the_skill_work_on_the_fictional_cv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contexte, brouillon écrit à la main selon le schéma, vérification, rendu : sans LLM."""
    env = prepare_environment(tmp_path, monkeypatch)
    uid = str(env["offers"][0].uid)
    context_file = tmp_path / "out" / "cv" / "ctx.json"
    context_file.parent.mkdir(parents=True)
    result = invoke(env, "context", uid, "--output", str(context_file))
    assert result.exit_code == 0, result.output
    context = json.loads(context_file.read_text(encoding="utf-8"))
    assert context["offer"]["uid"] == uid and "identity" not in context
    written = draft(offer_uid=context["offer"]["uid"], cv_hash=context["cv_hash"]).model_dump()
    brouillon = tmp_path / "out" / "cv" / "brouillon.json"
    brouillon.write_text(json.dumps(written), encoding="utf-8")
    verified = invoke(env, "verify", str(brouillon))
    assert verified.exit_code == 0, verified.output
    rendered = invoke(env, "render", str(brouillon))
    assert rendered.exit_code in (0, 6), rendered.output
    produced = {p.suffix for p in (tmp_path / "out" / "cv").iterdir()}
    assert {".pdf", ".md", ".json"} <= produced

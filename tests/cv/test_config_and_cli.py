from pathlib import Path

import pytest
from typer.testing import CliRunner

from vigie.cv.config import CvConfig
from vigie.radar.cli import root
from vigie.radar.config import ConfigError, load_config_text

ROOT = Path(__file__).parents[2]
EXAMPLE_RADAR = ROOT / "config" / "radar.example.yaml"
EXAMPLE_CV = ROOT / "config" / "cv.example.yaml"
EXAMPLE_PROFILE = ROOT / "config" / "profile.example.yaml"
runner = CliRunner()

SEARCHES = "searches:\n  - { name: s, keywords: [a], departments: ['69'] }\n"


def uncommented_example() -> str:
    lines = EXAMPLE_RADAR.read_text().splitlines()
    start = lines.index("# cv:")
    return "\n".join(line.removeprefix("# ") for line in lines[start:] if line.startswith("#"))


def test_config_without_cv_section_is_unchanged() -> None:
    assert load_config_text(SEARCHES).cv is None


def test_commented_example_block_is_valid_once_uncommented() -> None:
    cfg = load_config_text(SEARCHES + uncommented_example())
    assert cfg.cv is not None
    assert cfg.cv.enabled and cfg.cv.order == "recent_first" and cfg.cv.key_max == 3


def test_defaults_follow_the_spec() -> None:
    cfg = CvConfig()
    assert cfg.enabled is False
    assert cfg.relevance.provider == "jev" and cfg.relevance.model is None
    assert cfg.relevance.question == "noul" and cfg.relevance.weights is None
    assert cfg.letter.max_words == 250
    assert cfg.order == "recent_first" and cfg.key_max == 3
    assert (
        cfg.llm.max_tool_calls == 4
        and cfg.llm.max_total_tokens == 40000
        and cfg.llm.max_tokens == 4000
        and cfg.llm.temperature == 0.2
    )


@pytest.mark.parametrize(
    "block",
    [
        "cv: {pages: 2}",
        "cv: {max_bullets_per_experience: 4}",
        "cv: {order: random}",
        "cv: {key_max: 0}",
        "cv: {language: de}",
        "cv: {unknown: 1}",
        "cv: {llm: {enabled: true}}",
        "cv: {llm: {model: sans-fournisseur}}",
        "cv: {verify: {llm_check: true}}",
        "cv: {relevance: {provider: embeddings, weights: {semantic: 0, lexical: 0}}}",
        "cv: {weights: {semantic: 0.7, lexical: 0.3}}",  # déplacé sous `relevance`
        "cv: {enabled: true, relevance: {provider: jev}}",  # modèle obligatoire
        "cv: {relevance: {provider: jev, model: typesafe/jev-latest}}",
        "cv: {relevance: {provider: embeddings, model: typesafe/jev-1.14}}",
        "cv: {relevance: {provider: jev, model: typesafe/jev-1.14, "
        "weights: {semantic: 1, lexical: 0}}}",
        "cv: {relevance: {provider: embeddings, question: score}}",
    ],
)
def test_invalid_cv_sections_are_refused(block: str) -> None:
    with pytest.raises(ConfigError):
        load_config_text(SEARCHES + block + "\n")


def write_config(tmp_path: Path, cv_block: str, with_match: bool = True) -> Path:
    match = (
        f"match:\n  enabled: true\n  profile: {EXAMPLE_PROFILE}\n"
        "  embeddings: {provider: local, model: m}\n"
        if with_match
        else ""
    )
    path = tmp_path / "radar.yaml"
    path.write_text(SEARCHES + match + cv_block, encoding="utf-8")
    return path


def test_check_reports_counts_and_hash(tmp_path: Path) -> None:
    config = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  enabled: true\n  source: {EXAMPLE_CV}\n",
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert "3 emploi(s), 17 accomplissement(s), 3 groupe(s) de compétences" in result.output
    assert "empreinte du CV :" in result.output
    assert "profile.yaml" not in result.output  # plus de comparaison avec le profil
    assert "rédaction LLM : désactivée" in result.output
    # aucune valeur du CV dans la sortie
    for secret in ("Camille", "Exemple SAS", "example.com", "40 000", "Alpha Industrie"):
        assert secret not in result.output


def test_check_fails_without_cv_section_or_file(tmp_path: Path) -> None:
    result = runner.invoke(root, ["cv", "check", "--config", str(write_config(tmp_path, ""))])
    assert result.exit_code == 1 and "section cv absente" in result.output
    missing = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  source: {tmp_path / 'absent.yaml'}\n",
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(missing)])
    assert result.exit_code == 1 and "illisible" in result.output
    result = runner.invoke(root, ["cv", "check", "--config", str(tmp_path / "nope.yaml")])
    assert result.exit_code == 1


def test_check_llm_requires_the_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    block = (
        "cv:\n  relevance:\n    provider: embeddings\n"
        f"  source: {EXAMPLE_CV}\n  llm: {{enabled: true, model: a/b}}\n"
    )
    config = write_config(tmp_path, block)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # pas de .env
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 1 and "OPENROUTER_API_KEY" in result.output
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test-value")
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 0
    assert "secrets : présents" in result.output and "sk-test-value" not in result.output


def test_vigie_run_template_is_identical_to_the_example() -> None:
    template = ROOT / "examples" / "vigie-run" / "config" / "radar.yaml"
    assert template.read_text() == EXAMPLE_RADAR.read_text()


def test_check_reports_template_and_page_1(tmp_path: Path) -> None:
    config = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  source: {EXAMPLE_CV}\n  language: auto\n",
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 0, result.output
    assert "gabarit : version" in result.output
    assert "page 1 (fr) : tient sur une page" in result.output
    assert "page 1 (en) : tient sur une page" in result.output
    only_en = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  source: {EXAMPLE_CV}\n  language: en\n",
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(only_en)])
    assert "page 1 (en)" in result.output and "page 1 (fr)" not in result.output


def test_check_fails_when_page_1_overflows(tmp_path: Path) -> None:
    long = EXAMPLE_CV.read_text().replace(
        "15 ans d'expérience en production.", "15 ans d'expérience. " + "Très long. " * 800
    )
    source = tmp_path / "cv.yaml"
    source.write_text(long, encoding="utf-8")
    config = write_config(
        tmp_path, f"cv:\n  relevance:\n    provider: embeddings\n  source: {source}\n"
    )
    result = runner.invoke(root, ["cv", "check", "--config", str(config)])
    assert result.exit_code == 1 and "page 1 (fr) : déborde" in result.output
    assert "Très long" not in result.output

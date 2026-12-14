import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from vigie.career.source import load_cv_file
from vigie.cv.schema import (
    DraftError,
    draft_json_schema,
    draft_json_schema_text,
    ensure_matches_cv,
    load_draft_file,
    load_draft_text,
)
from vigie.radar.cli import root

EXAMPLE_CV = Path(__file__).parents[2] / "config" / "cv.example.yaml"
runner = CliRunner()


XP_TEXT = "12 ans en développement d'applications de données testées et monitorées en production."


def valid_draft(cv_hash: str | None = None) -> dict[str, Any]:
    return {
        "offer_uid": "abc123",
        "cv_hash": cv_hash or load_cv_file(EXAMPLE_CV).cv_hash,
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
        "skills": [{"group": "IA", "items": ["rag", "embeddings"]}],
        "layout": "key_first",
        "key_achievements": [
            {
                "source": "ach.alpha-rag",
                "title": "ach.alpha-rag.t-assistant",
                "summary": None,
                "bullets": [{"source": "ach.alpha-rag.1", "text": None}],
            }
        ],
        "achievements": [
            {
                "source": "ach.exemple-team",
                "title": None,
                "summary": "Encadrement d'une équipe.",
                "bullets": [],
            }
        ],
        "letter": [{"text": "Madame, Monsieur,", "sources": ["offer", "ach.alpha-rag"]}],
        "gaps": ["kubernetes"],
        "rationale": "Accomplissement ancien mais très pertinent : section clé.",
    }


def dump(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False)


def test_valid_draft_loads_and_matches_the_example_cv() -> None:
    draft = load_draft_text(dump(valid_draft()))
    assert draft.layout == "key_first" and draft.key_achievements[0].summary is None
    ensure_matches_cv(draft, load_cv_file(EXAMPLE_CV).cv_hash)


def test_empty_optional_parts_are_valid() -> None:
    data = valid_draft() | {
        "layout": "chronological",
        "key_achievements": [],
        "letter": [],
        "gaps": [],
        "summary": [],
        "rationale": "",
    }
    assert load_draft_text(dump(data)).letter == []


def test_hash_mismatch_is_refused_without_echoing_values() -> None:
    draft = load_draft_text(dump(valid_draft("0" * 64)))
    with pytest.raises(DraftError, match="cv_hash") as err:
        ensure_matches_cv(draft, load_cv_file(EXAMPLE_CV).cv_hash)
    assert "0" * 8 not in str(err.value)


def removing(key: str) -> dict[str, Any]:
    data = valid_draft()
    del data[key]
    return data


@pytest.mark.parametrize(
    "data, where",
    [
        (valid_draft() | {"extra": 1}, "extra"),
        (valid_draft() | {"identity": {"name": "X"}}, "identity"),  # jamais dans un brouillon
        (valid_draft() | {"language": "de"}, "language"),
        (valid_draft() | {"layout": "free"}, "layout"),
        (valid_draft() | {"cv_hash": "abc"}, "cv_hash"),
        (valid_draft() | {"offer_uid": ""}, "offer_uid"),
        (valid_draft() | {"headline": ""}, "headline"),
        (valid_draft() | {"summary": [{"text": "x", "sources": []}]}, "summary.0.sources"),
        (valid_draft() | {"summary": [{"text": "", "sources": ["sum.1"]}]}, "summary.0.text"),
        (valid_draft() | {"letter": [{"text": "x", "sources": []}]}, "letter.0.sources"),
        (valid_draft() | {"letter": [{"text": "x", "sources": ["Bad Id"]}]}, "letter.0.sources"),
        (
            valid_draft() | {"achievements": [{"source": "x y", "summary": None, "bullets": []}]},
            "achievements.0",
        ),
        (
            valid_draft() | {"achievements": [{"source": "ach.a", "summary": "", "bullets": []}]},
            "achievements.0",
        ),
        (valid_draft() | {"achievements": [{"source": "ach.a"}]}, "achievements.0.summary"),
        (valid_draft() | {"highlights": {"jobs": ["job.a"]}}, "highlights.terms"),
        (valid_draft() | {"skills": [{"group": "", "items": []}]}, "skills.0.group"),
        (removing("rationale"), "rationale"),
        (removing("gaps"), "gaps"),
        (removing("key_achievements"), "key_achievements"),
    ],
)
def test_invalid_drafts_are_refused(data: dict[str, Any], where: str) -> None:
    with pytest.raises(DraftError, match="Brouillon invalide") as err:
        load_draft_text(dump(data))
    assert where in str(err.value)
    assert "Ingénieur" not in str(err.value) and "Bad Id" not in str(err.value)


def test_not_json_and_not_an_object() -> None:
    with pytest.raises(DraftError, match="JSON invalide"):
        load_draft_text("{")
    with pytest.raises(DraftError, match="objet JSON"):
        load_draft_text("[1]")


def test_unreadable_file_message_has_no_path(tmp_path: Path) -> None:
    with pytest.raises(DraftError) as err:
        load_draft_file(tmp_path / "secret-name.json")
    assert "secret-name" not in str(err.value)
    path = tmp_path / "ok.json"
    path.write_text(dump(valid_draft()), encoding="utf-8")
    assert load_draft_file(path).offer_uid == "abc123"


def test_json_schema_is_strict_and_complete() -> None:
    schema = draft_json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(valid_draft())  # tous les champs, sans valeur par défaut
    for name, definition in schema["$defs"].items():
        assert definition["additionalProperties"] is False, name
        assert "default" not in json.dumps(definition), name
    assert schema["properties"]["layout"]["enum"] == ["chronological", "key_first"]
    assert "identity" not in schema["properties"]


def test_schema_text_is_stable_json() -> None:
    text = draft_json_schema_text()
    assert text.endswith("}\n") and json.loads(text) == draft_json_schema()
    assert draft_json_schema_text() == text


def test_schema_command_prints_and_writes(tmp_path: Path) -> None:
    result = runner.invoke(root, ["cv", "schema"])
    assert result.exit_code == 0
    assert result.output == draft_json_schema_text()
    target = tmp_path / "draft.schema.json"
    result = runner.invoke(root, ["cv", "schema", "--output", str(target)])
    assert result.exit_code == 0 and "ligne(s)" in result.output
    assert target.read_text(encoding="utf-8") == draft_json_schema_text()
    result = runner.invoke(root, ["cv", "schema", "--output", str(tmp_path / "no" / "x.json")])
    assert result.exit_code == 1 and "Écriture impossible" in result.output


def test_title_is_required_and_is_null_or_an_id() -> None:
    data = valid_draft()
    del data["key_achievements"][0]["title"]
    with pytest.raises(DraftError):
        load_draft_text(dump(data))
    for bad in (3, "", "Pas un id", ["x"]):
        data = valid_draft()
        data["key_achievements"][0]["title"] = bad
        with pytest.raises(DraftError):
            load_draft_text(dump(data))
    data = valid_draft()
    data["achievements"][0]["title"] = "ach.exemple-team"
    assert load_draft_text(dump(data)).achievements[0].title == "ach.exemple-team"


def test_llm_response_schema_is_page_one_only_without_refs() -> None:
    from vigie.cv.schema import llm_draft_response_schema

    schema = llm_draft_response_schema()
    assert "$ref" not in json.dumps(schema) and "$defs" not in schema
    assert schema["additionalProperties"] is False
    for name in ("layout", "key_achievements", "achievements", "rationale"):
        assert name not in schema["properties"]  # la page 2 est choisie par le code

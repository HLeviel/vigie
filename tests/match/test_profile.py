from pathlib import Path

import pytest

from tests.match.helpers import example_cv
from vigie.career.skills import canonical_skill, normalize_skill
from vigie.career.source import load_cv_text
from vigie.match.profile import (
    ProfileError,
    load_match_profile,
    load_profile_file,
    load_profile_text,
)

EXAMPLE = Path(__file__).parents[2] / "config" / "profile.example.yaml"

MINIMAL = """
target_roles: [data engineer]
skills:
  must_have: [Python]
"""


def test_example_profile_is_valid() -> None:
    profile = load_profile_file(EXAMPLE, example_cv())
    assert profile.skills.must_have == [
        "python",
        "sql",
        "retrieval augmented generation",
        "amazon web services",
    ]
    assert profile.career.achievements  # l'accroche et les missions viennent de cv.yaml
    assert profile.preferences.min_salary == 55000


def test_skills_are_normalized_and_use_synonyms() -> None:
    assert normalize_skill("  Machine   Learning ") == "machine learning"
    assert normalize_skill("Données") == "donnees"
    assert canonical_skill("ML") == "machine learning"
    assert canonical_skill("LLM") == "large language model"
    assert canonical_skill("AWS") == "amazon web services"
    assert canonical_skill("Rust") == "rust"  # sans synonyme : forme normalisée


def test_duplicates_after_synonyms_are_merged() -> None:
    profile = load_profile_text(
        MINIMAL.replace("[Python]", "[ML, machine learning, Python]"), example_cv()
    )
    assert profile.skills.must_have == ["machine learning", "python"]


def test_skill_cannot_be_wanted_and_avoided() -> None:
    text = MINIMAL + "  avoid: [python]\n"
    with pytest.raises(ProfileError):
        load_profile_text(text, example_cv())
    # y compris par synonyme
    with pytest.raises(ProfileError):
        load_profile_text(
            MINIMAL.replace("[Python]", "[AWS]") + "  avoid: [amazon web services]\n", example_cv()
        )


def test_nice_to_have_does_not_repeat_must_have() -> None:
    profile = load_profile_text(MINIMAL + "  nice_to_have: [python, sql]\n", example_cv())
    assert profile.skills.nice_to_have == ["sql"]


def test_strict_schema_rejects_unknown_keys() -> None:
    with pytest.raises(ProfileError) as exc:
        load_profile_text(MINIMAL + "extra: 1\n", example_cv())
    assert "extra" in str(exc.value)


def test_errors_never_repeat_the_value() -> None:
    secret = "valeur-confidentielle-xyz"
    bad = f"""
target_roles: [a]
skills: {{must_have: [x]}}
preferences: {{remote: [{secret}], min_salary: {secret}, languages: [{secret}]}}
"""
    with pytest.raises(ProfileError) as exc:
        load_profile_text(bad, example_cv())
    assert secret not in str(exc.value)
    assert "preferences.remote" in str(exc.value)


@pytest.mark.parametrize(
    "extra",
    [
        "preferences: {min_salary: 0}",
        "preferences: {min_salary: -1}",
        "preferences: {languages: [fra]}",
        "preferences: {contract_types: [CDX]}",
    ],
)
def test_invalid_values(extra: str) -> None:
    with pytest.raises(ProfileError):
        load_profile_text(MINIMAL + extra + "\n", example_cv())


def test_empty_roles_and_skills_are_refused() -> None:
    with pytest.raises(ProfileError):
        load_profile_text("target_roles: []\nskills: {}\n", example_cv())
    with pytest.raises(ProfileError):
        load_profile_text("target_roles: ['  ']\nskills: {}\n", example_cv())
    with pytest.raises(ProfileError):
        load_profile_text("target_roles: [a]\nskills: {must_have: ['  ']}\n", example_cv())


@pytest.mark.parametrize("field", ["summary", "experiences"])
def test_moved_fields_are_refused_with_the_move_named(field: str) -> None:
    value = "texte" if field == "summary" else "[{title: t, start: 2020-01}]"
    with pytest.raises(ProfileError) as exc:
        load_profile_text(f"{field}: {value}\n" + MINIMAL, example_cv())
    assert field in str(exc.value) and "cv.yaml" in str(exc.value)
    assert "texte" not in str(exc.value)


def test_yaml_errors_give_position_only() -> None:
    with pytest.raises(ProfileError) as exc:
        load_profile_text("target_roles: [secret-oups\n", example_cv())
    assert "ligne" in str(exc.value)
    assert "secret-oups" not in str(exc.value)
    with pytest.raises(ProfileError):
        load_profile_text("- une\n- liste\n", example_cv())


def test_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(ProfileError):
        load_profile_file(tmp_path / "absent.yaml", example_cv())


def test_hash_is_stable_across_formatting_and_list_order() -> None:
    a = load_profile_text(MINIMAL + "  nice_to_have: [sql, docker]\n", example_cv())
    b = load_profile_text(
        """
target_roles: [data engineer]
skills:
  nice_to_have: [Docker, SQL]
  must_have: [python]
""",
        example_cv(),
    )
    assert a.profile_hash == b.profile_hash
    assert len(a.profile_hash) == 64


def test_hash_changes_with_the_content() -> None:
    base = load_profile_text(MINIMAL, example_cv()).profile_hash
    for changed in (
        MINIMAL.replace("data engineer", "ml engineer"),
        MINIMAL.replace("Python", "Rust"),
        MINIMAL + "preferences: {min_salary: 50000}\n",
    ):
        assert load_profile_text(changed, example_cv()).profile_hash != base


def test_hash_covers_cv_yaml_but_not_the_identity_block() -> None:
    cv_text = (Path(__file__).parents[2] / "config" / "cv.example.yaml").read_text("utf-8")
    base = load_profile_text(MINIMAL, load_cv_text(cv_text)).profile_hash
    changed = cv_text.replace("Conception d'un moteur RAG", "Création d'un moteur RAG")
    assert changed != cv_text
    assert load_profile_text(MINIMAL, load_cv_text(changed)).profile_hash != base
    # le bloc identity n'entre pas dans cv_hash, donc pas dans profile_hash
    renamed = cv_text.replace("name:", "name: X", 1) if "name:" in cv_text else cv_text
    assert load_profile_text(MINIMAL, load_cv_text(renamed)).profile_hash == base


def test_profile_without_attached_cv_has_no_hash() -> None:
    from vigie.match.profile import Profile

    profile = Profile.model_validate({"target_roles": ["a"], "skills": {}})
    with pytest.raises(ProfileError, match="CV de référence"):
        profile.profile_hash  # noqa: B018


def test_match_profile_needs_the_cv_section_and_a_valid_cv(tmp_path: Path) -> None:
    from tests.match.helpers import match_config

    config = match_config(EXAMPLE)
    assert load_match_profile(config).career.achievements
    assert config.cv_source is not None
    with pytest.raises(ProfileError, match="section cv absente"):
        load_match_profile(config.model_copy().attach_cv_source(None))
    broken = tmp_path / "cv.yaml"
    broken.write_text("identity: [", encoding="utf-8")
    with pytest.raises(ProfileError):
        load_match_profile(config.model_copy().attach_cv_source(broken))

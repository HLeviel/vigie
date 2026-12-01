from pathlib import Path

import pytest

from vigie.cv.source import CvSourceError, compare_with_profile, load_cv_file, load_cv_text
from vigie.match.profile import load_profile_file

ROOT = Path(__file__).parents[2]
EXAMPLE_CV = ROOT / "config" / "cv.example.yaml"
EXAMPLE_PROFILE = ROOT / "config" / "profile.example.yaml"

MINIMAL = """
identity: {name: "A B", headline: "Dév"}
experiences:
  - id: exp.a
    title: "Dév"
    company: "Acme"
    start: 2020-01
    achievements:
      - {id: exp.a.1, text: "Fait une chose.", skills: [Python, RAG]}
"""


def test_example_is_valid_and_complete() -> None:
    cv = load_cv_file(EXAMPLE_CV)
    assert len(cv.experiences) == 2
    assert cv.achievement_count() == 3
    assert cv.experiences[0].end is None
    assert cv.experiences[0].achievements[0].skills == [
        "retrieval augmented generation",
        "python",
        "amazon web services",
    ]
    assert len(cv.cv_hash) == 64


def test_example_is_fictive() -> None:
    text = EXAMPLE_CV.read_text()
    assert "example.com" in text and "Exemple" in text


def test_hash_ignores_identity_formatting_and_skill_order() -> None:
    base = load_cv_text(MINIMAL)
    other = MINIMAL.replace('{name: "A B", headline: "Dév"}', '{name: "Z", headline: "Autre"}')
    other = other.replace("[Python, RAG]", "[rag, python]")
    assert load_cv_text(other).cv_hash == base.cv_hash


def test_hash_changes_with_content() -> None:
    changed = MINIMAL.replace("Fait une chose.", "Fait autre chose.")
    assert load_cv_text(changed).cv_hash != load_cv_text(MINIMAL).cv_hash


def test_skills_use_the_match_synonym_table() -> None:
    cv = load_cv_text(MINIMAL)
    assert cv.experiences[0].achievements[0].skills == ["python", "retrieval augmented generation"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("exp.a.1", "exp.a"),  # identifiant dupliqué
        ("id: exp.a\n", "id: Exp A\n"),  # forme d'identifiant
        ("start: 2020-01", "start: 2020-13"),
        ("start: 2020-01", "start: 2020-01\n    end: 2019-12"),
        ("achievements:", "extra: 1\n    achievements:"),  # champ inconnu
        ('text: "Fait une chose."', 'text: "   "'),
    ],
)
def test_invalid_documents_are_refused_without_echoing_values(old: str, new: str) -> None:
    with pytest.raises(CvSourceError) as err:
        load_cv_text(MINIMAL.replace(old, new))
    assert "Acme" not in str(err.value)
    assert "Fait une chose" not in str(err.value)


def test_missing_identity_and_bad_yaml() -> None:
    with pytest.raises(CvSourceError, match="identity"):
        load_cv_text("summary: []")
    with pytest.raises(CvSourceError, match="YAML invalide"):
        load_cv_text("a: [")
    with pytest.raises(CvSourceError, match="dictionnaire"):
        load_cv_text("- 1")


def test_unreadable_file_message_has_no_path(tmp_path: Path) -> None:
    with pytest.raises(CvSourceError) as err:
        load_cv_file(tmp_path / "secret-name.yaml")
    assert "secret-name" not in str(err.value)


def test_example_cv_and_example_profile_diverge_only_where_expected() -> None:
    cv = load_cv_file(EXAMPLE_CV)
    profile = load_profile_file(EXAMPLE_PROFILE)
    lines = compare_with_profile(cv, profile)
    # les deux exemples sont indépendants : toute ligne désigne une position, jamais une valeur
    assert all("Exemple" not in line and "Modèle" not in line for line in lines)


def test_compare_with_profile_reports_each_divergence() -> None:
    cv = load_cv_text(MINIMAL)
    profile = load_profile_file(EXAMPLE_PROFILE)
    first = profile.experiences[0]
    same = profile.model_copy(
        update={
            "experiences": [
                first.model_copy(
                    update={"title": "Dév", "company": "ACME", "start": "2020-01", "end": None}
                )
            ]
        }
    )
    assert compare_with_profile(cv, same) == []
    shifted = same.model_copy(
        update={
            "experiences": [
                same.experiences[0].model_copy(
                    update={"title": "Autre", "start": "2019-01", "end": "2021-01"}
                ),
                first.model_copy(update={"company": "Ailleurs"}),
            ]
        }
    )
    assert compare_with_profile(cv, shifted) == [
        "expérience 1 du CV (profil : 1) : intitulé différent",
        "expérience 1 du CV (profil : 1) : début différent",
        "expérience 1 du CV (profil : 1) : fin différente",
        "expérience 2 du profil : absente du CV",
    ]
    assert compare_with_profile(cv, profile.model_copy(update={"experiences": []})) == [
        "expérience 1 du CV : employeur absent du profil"
    ]

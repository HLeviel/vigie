from pathlib import Path

import pytest

from vigie.cv.source import CvSourceError, compare_with_profile, load_cv_file, load_cv_text
from vigie.match.profile import load_profile_file

ROOT = Path(__file__).parents[2]
EXAMPLE_CV = ROOT / "config" / "cv.example.yaml"
EXAMPLE_PROFILE = ROOT / "config" / "profile.example.yaml"
OLD_FORMAT_HASH = "cd3a095bc0e7ee6b342f068d0ed1f46674c9d6a46597ab44ebbc1b36a1139558"

MINIMAL = """
identity: {name: "A B", headline: "Dév"}
career:
  - id: job.a
    title: "Dév"
    employer: "Acme"
    start: 2020-01
    end: 2022-12
    description: "Éditeur (clients : Zeta Corp, Omega)."
    sectors: [logiciel]
achievements:
  - id: ach.a
    job: job.a
    client: "Zeta Corp"
    start: 2021-01
    end: 2021-06
    title: "Un titre"
    summary: "Fait une chose."
    skills: [Python, RAG]
skills_groups:
  - {name: "IA", items: [Python, RAG]}
"""


def test_example_is_valid_and_rich_enough_for_later_steps() -> None:
    cv = load_cv_file(EXAMPLE_CV)
    assert len(cv.achievements) >= 15
    assert len(cv.career) == 3 and cv.career[0].end is None
    lengths = sorted(len(a.summary) + sum(len(b.text) for b in a.bullets) for a in cv.achievements)
    shortest = min(len(a.summary) for a in cv.achievements)
    assert shortest < 90 and lengths[-1] > 280  # de une à quatre lignes environ
    freelance_clients = {a.client for a in cv.achievements if a.job == "job.freelance"}
    assert len(freelance_clients - {None}) >= 3
    # des accomplissements anciens (avant 2016) liés à l'IA, pour tester la section clé plus tard
    old_ai = [
        a
        for a in cv.achievements
        if a.end is not None and a.end < "2016-01" and {"machine learning", "nlp"} & set(a.skills)
    ]
    assert len(old_ai) >= 2
    assert len(cv.cv_hash) == 64


def test_example_is_fictive() -> None:
    text = EXAMPLE_CV.read_text()
    assert "example.com" in text and "Exemple" in text


def test_skills_use_the_match_synonym_table() -> None:
    cv = load_cv_text(MINIMAL)
    assert cv.achievements[0].skills == ["python", "retrieval augmented generation"]
    assert cv.skills_groups[0].items == ["python", "retrieval augmented generation"]


def test_description_is_normalized_and_optional() -> None:
    cv = load_cv_text(MINIMAL.replace('"Éditeur (clients', '"  Éditeur   (clients'))
    assert cv.career[0].description == "Éditeur (clients : Zeta Corp, Omega)."
    without = MINIMAL.replace('    description: "Éditeur (clients : Zeta Corp, Omega)."\n', "")
    without = without.replace('    client: "Zeta Corp"\n', "")
    assert load_cv_text(without).career[0].description == ""


def test_hash_ignores_identity_formatting_and_skill_order() -> None:
    base = load_cv_text(MINIMAL)
    other = MINIMAL.replace('{name: "A B", headline: "Dév"}', '{name: "Z", headline: "Autre"}')
    other = other.replace("skills: [Python, RAG]", "skills: [rag, python]")
    other = other.replace("items: [Python, RAG]", "items: [rag, python]")
    assert load_cv_text(other).cv_hash == base.cv_hash
    assert load_cv_text(MINIMAL).cv_hash == base.cv_hash  # stable d'un chargement à l'autre


@pytest.mark.parametrize(
    "old, new",
    [
        ("Fait une chose.", "Fait autre chose."),
        ('title: "Un titre"', 'title: "Autre titre"'),
        ("start: 2021-01", "start: 2021-02"),
        ("sectors: [logiciel]", "sectors: [santé]"),
        ('employer: "Acme"', 'employer: "Autre"'),
        ("items: [Python, RAG]", "items: [Python]"),
    ],
)
def test_hash_changes_with_content(old: str, new: str) -> None:
    assert load_cv_text(MINIMAL.replace(old, new)).cv_hash != load_cv_text(MINIMAL).cv_hash


def test_hash_depends_on_the_order_of_jobs_and_achievements() -> None:
    cv = load_cv_file(EXAMPLE_CV)
    shuffled = cv.model_copy(update={"achievements": list(reversed(cv.achievements))})
    assert shuffled.cv_hash != cv.cv_hash


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("id: ach.a", "id: job.a", "identifiants non uniques"),
        ("id: job.a", "id: Job A", "identifiant attendu"),
        ("start: 2020-01", "start: 2020-13", "mois attendu"),
        ("end: 2022-12", "end: 2019-12", "postérieur"),
        ("end: 2021-06", "end: 2020-12", "postérieur"),
        ("job: job.a", "job: job.zz", "emploi de rattachement inconnu"),
        ("start: 2021-01", "start: 2019-12", "début antérieur"),
        ("end: 2021-06", "end: 2023-01", "fin postérieure"),
        ("end: 2021-06", "end: null", "fin postérieure"),
        ('    title: "Un titre"\n', "", "title"),
        ("    skills: [Python, RAG]\n", "    skills: [Python, RAG]\n    extra: 1\n", "extra"),
        ('summary: "Fait une chose."', 'summary: "   "', "vide"),
        ('employer: "Acme"', 'company: "Acme"', "employer"),
    ],
)
def test_invalid_documents_are_refused_without_echoing_values(
    old: str, new: str, message: str
) -> None:
    assert old in MINIMAL
    with pytest.raises(CvSourceError, match=message) as err:
        load_cv_text(MINIMAL.replace(old, new))
    text = str(err.value)
    for value in ("Acme", "Zeta Corp", "Fait une chose", "Un titre", "zeta corp", "Autre SA"):
        assert value not in text


def test_open_ended_job_accepts_open_ended_achievement() -> None:
    text = MINIMAL.replace("end: 2022-12", "end: null").replace("end: 2021-06", "end: null")
    cv = load_cv_text(text)
    assert cv.career[0].end is None and cv.achievements[0].end is None


def test_old_sections_are_gone() -> None:
    for key in ("experiences", "projects"):
        with pytest.raises(CvSourceError, match=key):
            load_cv_text(MINIMAL + f"\n{key}: []\n")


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


def test_compare_with_profile_reports_each_divergence() -> None:
    cv = load_cv_text(MINIMAL)
    profile = load_profile_file(EXAMPLE_PROFILE)
    first = profile.experiences[0]
    same = profile.model_copy(
        update={
            "experiences": [
                first.model_copy(
                    update={"title": "Dév", "company": "ACME", "start": "2020-01", "end": "2022-12"}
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
        "emploi 1 du CV (profil : 1) : intitulé différent",
        "emploi 1 du CV (profil : 1) : début différent",
        "emploi 1 du CV (profil : 1) : fin différente",
        "expérience 2 du profil : absente du parcours du CV",
    ]
    assert compare_with_profile(cv, profile.model_copy(update={"experiences": []})) == [
        "emploi 1 du CV : employeur absent du profil"
    ]


def test_skill_labels_keep_the_spelling_while_items_are_normalized() -> None:
    cv = load_cv_text(MINIMAL)
    group = cv.skills_groups[0]
    assert group.items == ["python", "retrieval augmented generation"]
    assert group.labels == ["Python", "RAG"]  # graphie saisie, dans l'ordre des compétences


def test_skill_labels_are_deduplicated_and_never_typed() -> None:
    both = MINIMAL.replace(
        "items: [Python, RAG]", "items: [rag, Retrieval Augmented  Generation, python]"
    )
    group = load_cv_text(both).skills_groups[0]
    assert group.items == ["retrieval augmented generation", "python"]
    assert group.labels == ["rag", "python"]
    typed = MINIMAL.replace("items: [Python, RAG]", "items: [Python], labels: [X]")
    with pytest.raises(CvSourceError, match="labels"):
        load_cv_text(typed)


def test_hash_ignores_the_spelling_of_skills() -> None:
    other = MINIMAL.replace("items: [Python, RAG]", "items: [PYTHON, rag]")
    assert load_cv_text(other).cv_hash == load_cv_text(MINIMAL).cv_hash


def test_skill_group_items_must_be_a_list() -> None:
    with pytest.raises(CvSourceError, match="skills_groups"):
        load_cv_text(MINIMAL.replace("items: [Python, RAG]", "items: Python"))


# --- intitulés multiples (spec 1.10) --------------------------------------------------------------


def _with_alt(extra: str = "") -> str:
    alt = f'    alt_titles:\n      - id: ach.alpha-eval.t-x\n        text: "Autre"\n{extra}'
    marker = "    summary: \"Mise en place d'un jeu d'évaluation"
    return EXAMPLE_CV.read_text().replace(marker, alt + marker, 1)


def test_example_has_alternative_titles_and_english_titles() -> None:
    cv = load_cv_file(EXAMPLE_CV)
    with_alt = [item for item in cv.achievements if item.alt_titles]
    assert 3 <= len(with_alt) <= 4
    assert all(item.title_en for item in with_alt)
    assert any(alt.text_en for item in with_alt for alt in item.alt_titles)


def test_title_ids_are_unique_in_the_whole_file() -> None:
    text = EXAMPLE_CV.read_text().replace("ach.alpha-rag.t-search", "ach.alpha-agent")
    with pytest.raises(CvSourceError, match="identifiants non uniques"):
        load_cv_text(text)
    with pytest.raises(CvSourceError, match="identifiants non uniques"):
        load_cv_text(
            EXAMPLE_CV.read_text().replace("ach.alpha-rag.t-search", "ach.alpha-rag.t-assistant")
        )


def test_title_texts_are_cleaned_and_must_not_be_empty() -> None:
    cv = load_cv_text(
        EXAMPLE_CV.read_text().replace(
            '"Recherche sémantique sur 40 000 documents"', '"  Recherche   sémantique "'
        )
    )
    rag = next(item for item in cv.achievements if item.id == "ach.alpha-rag")
    assert rag.alt_titles[1].text == "Recherche sémantique"
    for bad in (
        '"Recherche sémantique sur 40 000 documents"',
        '"Moteur de recherche documentaire RAG"',
    ):
        with pytest.raises(CvSourceError):
            load_cv_text(EXAMPLE_CV.read_text().replace(bad, '"   "', 1))


def test_alt_title_rejects_unknown_fields_and_bad_ids() -> None:
    with pytest.raises(CvSourceError):
        load_cv_text(_with_alt(extra="        texte: x\n"))
    with pytest.raises(CvSourceError):
        load_cv_text(_with_alt().replace("ach.alpha-eval.t-x", "Mauvais Id"))


def test_titles_change_the_hash() -> None:
    base = load_cv_text(EXAMPLE_CV.read_text())
    text = EXAMPLE_CV.read_text()
    for old, new in (
        ("Recherche sémantique sur 40 000", "Recherche sur 40 000"),
        ('"RAG document search engine"', '"RAG search"'),
    ):
        assert load_cv_text(text.replace(old, new)).cv_hash != base.cv_hash


def test_absent_or_empty_titles_keep_the_hash_of_the_old_format() -> None:
    plain = load_cv_text(EXAMPLE_CV.read_text())
    for item in plain.achievements:
        item.alt_titles, item.title_en = [], None
    data = plain.normalized_content()
    assert all("alt_titles" not in a and "title_en" not in a for a in data["achievements"])
    # Empreinte d'un CV sans intitulé supplémentaire (valeur calculée avant la spec 1.10).
    assert plain.cv_hash == OLD_FORMAT_HASH


def test_a_client_need_not_appear_in_the_job_description() -> None:
    other = MINIMAL.replace('client: "Zeta Corp"', 'client: "Autre SA"')
    without = MINIMAL.replace('    description: "Éditeur (clients : Zeta Corp, Omega)."\n', "")
    assert load_cv_text(other).achievements[0].client == "Autre SA"
    assert load_cv_text(without).achievements[0].client == "Zeta Corp"
    assert load_cv_text(without).career[0].description == ""

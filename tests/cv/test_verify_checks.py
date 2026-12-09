import pytest

from tests.cv.verify_helpers import CV, OFFER, check, draft, found, letter, with_text
from vigie.cv.verify import verify_draft
from vigie.cv.verify.checks import max_source_words

RAG = "ach.alpha-rag"
TEAM = "ach.exemple-team"


def test_a_clean_draft_has_no_rejection() -> None:
    assert check(draft()) == []


def test_example_cv_drafts_with_verbatim_texts_always_pass() -> None:
    every = [{"source": item.id, "text": None} for item in CV.achievements]
    assert check(draft(achievements=every, layout="chronological")) == []
    texts = [{"source": item.id, "text": item.text} for item in CV.achievements]
    assert check(draft(achievements=texts)) == []


# --- Sources -----------------------------------------------------------------------------------


def test_unknown_and_misplaced_sources_are_rejected() -> None:
    d = draft(
        summary=[{"text": "Ingénieur data et IA.", "sources": ["sum.9", "offer", "job.inconnu"]}],
        achievements=[{"source": "ach.inconnu", "text": None}, {"source": "sum.1", "text": None}],
    )
    assert found(check(d)) == {
        ("Sources", "sum.9"),
        ("Sources", "offer"),
        ("Sources", "job.inconnu"),
        ("Sources", "ach.inconnu"),
        ("Sources", "sum.1"),
    }


def test_offer_is_only_allowed_in_the_letter() -> None:
    d = draft(achievements=[{"source": "offer", "text": None}])
    assert found(check(d)) == {("Sources", "offer")}
    assert check(letter(("Le poste m'intéresse.", ["offer"]))) == []


def test_an_achievement_appears_at_most_once() -> None:
    d = draft(
        layout="key_first",
        key_achievements=[{"source": RAG, "text": None}],
        achievements=[{"source": RAG, "text": None}],
    )
    rejections = check(d)
    assert [(r.path, r.control, r.element) for r in rejections] == [
        ("achievements[0].source", "Sources", RAG)
    ]
    twice = draft(achievements=[{"source": TEAM, "text": None}, {"source": TEAM, "text": None}])
    assert found(check(twice)) == {("Sources", TEAM)}


def test_rejections_name_the_path_and_never_the_sentence() -> None:
    rejections = check(with_text(RAG, "Moteur RAG pour 7 clients stratégiques."))
    assert [(r.path, r.control, r.element) for r in rejections] == [
        ("achievements[0].text", "Chiffres", "7")
    ]


# --- Compétences -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, skill",
    [
        ("Moteur RAG déployé sur Kubernetes.", "kubernetes"),
        ("Moteur RAG et k8s en production.", "kubernetes"),  # synonyme
        ("RAG engine built with PyTorch.", None),  # inconnu du vocabulaire : voir « Entités »
        (
            "Moteur RAG et formation des équipes.",
            "formation",
        ),  # compétence d'un autre accomplissement
        ("Moteur RAG avec LLM.", "large language model"),
        ("Moteur RAG, parlant japonais.", "japonais"),
        ("RAG engine, fluent in Japanese.", "japonais"),
    ],
)
def test_skill_absent_from_the_source_is_rejected(text: str, skill: str | None) -> None:
    rejections = found(check(with_text(RAG, text)))
    if skill is None:
        assert not any(control == "Compétences" for control, _ in rejections)
    else:
        assert ("Compétences", skill) in rejections


def test_skills_of_the_source_and_their_synonyms_are_accepted() -> None:
    assert check(with_text(RAG, "Moteur de recherche RAG en Python sur AWS.")) == []
    assert check(with_text(RAG, "Retrieval augmented generation, Amazon Web Services.")) == []
    # LLM pour « grand modèle de langage » : permis si la compétence est dans la source
    assert check(with_text("ach.alpha-agent", "Assistant à base d'agents LLM sur AWS.")) == []


def test_short_ambiguous_forms_are_only_read_in_capitals() -> None:
    assert check(with_text(RAG, "Moteur RAG : j'ai conçu un moteur sur AWS.")) == []
    assert ("Compétences", "intelligence artificielle") in found(
        check(with_text(RAG, "Moteur RAG pour une AI générative."))
    )


def test_candidate_languages_are_facts_of_the_cv() -> None:
    d = draft(summary=[{"text": "Ingénieur data, anglais courant.", "sources": ["sum.1"]}])
    assert check(d) == []  # « Anglais » figure dans `languages`
    d = draft(summary=[{"text": "Ingénieur data, espagnol courant.", "sources": ["sum.1"]}])
    assert ("Compétences", "espagnol") in found(check(d))


def test_skills_line_must_exist_in_skills_groups() -> None:
    d = draft(
        skills=[
            {"group": "IA", "items": ["RAG", "Kubernetes", "k8s"]},
            {"group": "Inconnu", "items": ["python"]},
        ]
    )
    assert found(check(d)) == {("Compétences", "kubernetes"), ("Compétences", "Inconnu")}
    ok = draft(skills=[{"group": "Langages", "items": ["Python", "rag"]}])
    assert check(ok) == []  # un élément d'un autre groupe reste dans le CV de référence


def test_extra_skills_complete_the_vocabulary() -> None:
    text = "Moteur RAG avec Snowflake."
    assert not any(c == "Compétences" for c, _ in found(check(with_text(RAG, text))))
    rejected = found(check(with_text(RAG, text), extra_skills=["snowflake"]))
    assert ("Compétences", "snowflake") in rejected


# --- Entités -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, word",
    [
        ("Moteur RAG pour Google Cloud.", "Google"),
        ("Moteur RAG livré à Beta Santé.", "Beta"),  # client d'un autre accomplissement
        ("Moteur RAG chez Exemple SAS.", "Exemple"),  # employeur d'un autre emploi
        ("Moteur RAG, projet Phoenix.", "Phoenix"),
        ("RAG engine for Terraform users.", "Terraform"),
        ("Moteur RAG, projet Zorglub en production.", "Zorglub"),
    ],
)
def test_unknown_or_foreign_entities_are_rejected(text: str, word: str) -> None:
    assert ("Entités", word) in found(check(with_text(RAG, text)))


def test_entities_of_the_source_are_accepted() -> None:
    text = "Moteur RAG pour Alpha Industrie, chez Indépendant."
    assert check(with_text(RAG, text)) == []


def test_sentence_initial_capitals_and_skills_are_not_entities() -> None:
    assert check(with_text(RAG, "Conception d'un moteur RAG. Réponses rapides.")) == []
    # une compétence reconnue est jugée par « Compétences », pas par « Entités »
    rejections = found(check(with_text(RAG, "Moteur RAG avec Machine Learning.")))
    assert ("Entités", "Machine") not in rejections
    assert ("Compétences", "machine learning") in rejections


# --- Dates -------------------------------------------------------------------------------------


def test_years_and_durations_must_come_from_the_source() -> None:
    rejections = found(check(with_text(RAG, "Moteur RAG, depuis 2019, 8 ans d'expérience.")))
    assert {("Dates", "2019"), ("Dates", "8 ans")} <= rejections


# --- Mises en gras -----------------------------------------------------------------------------


def test_highlights_must_come_from_the_cv() -> None:
    d = draft(
        highlights={
            "jobs": ["job.freelance", "job.fantome"],
            "terms": ["santé", "Alpha Industrie", "logiciel", "Banque", "PME de l'industrie"],
        }
    )
    assert found(check(d)) == {("Mises en gras", "job.fantome"), ("Mises en gras", "Banque")}


# --- Présentation ------------------------------------------------------------------------------


def key(*sources: str) -> list[dict[str, object]]:
    return [{"source": s, "text": None} for s in sources]


def test_layout_rules() -> None:
    assert check(draft(layout="key_first", key_achievements=key(RAG), achievements=[])) == []
    empty = check(draft(layout="key_first", key_achievements=[]))
    assert [(r.control, r.element) for r in empty] == [("Présentation", "vide avec key_first")]
    mixed = check(draft(layout="chronological", key_achievements=key(RAG), achievements=[]))
    assert found(mixed) == {("Présentation", "1 élément(s) avec chronological")}
    many = key(RAG, TEAM, "ach.vigie", "ach.beta-nlp")
    too_many = check(draft(layout="key_first", key_achievements=many, achievements=[]))
    assert found(too_many) == {("Présentation", "4 > 3")}
    assert check(draft(layout="key_first", key_achievements=many, achievements=[]), key_max=4) == []


# --- gaps --------------------------------------------------------------------------------------


def test_gaps_must_not_appear_in_the_cv() -> None:
    d = draft(
        gaps=["Kubernetes", "terraform", "docker"],
        headline="Ingénieur IA",
        skills=[{"group": "IA", "items": ["rag", "k8s"]}],
        achievements=[{"source": RAG, "text": "Moteur RAG, aussi pour docker."}],
    )
    rejections = found(check(d))
    assert ("gaps", "kubernetes") in rejections  # via la ligne de compétences, synonyme compris
    assert ("gaps", "docker") in rejections  # via une reformulation
    assert ("gaps", "terraform") not in rejections
    assert check(draft(gaps=["kubernetes"])) == []


# --- Longueur ----------------------------------------------------------------------------------


def test_length_limits() -> None:
    long_text = "Moteur RAG " + "rapide " * 40
    longest = max_source_words(next(i for i in CV.achievements if i.id == RAG))
    assert ("Longueur", f"42 mots > {longest}") in found(check(with_text(RAG, long_text)))
    words = "Pourquoi ce poste. " + "Vos équipes recherchent des talents. " * 4
    two = letter((words, ["offer"]), (words, ["offer"]))
    assert check(two, letter_max_words=250) == []
    count = len(words.split()) * 2
    assert ("Longueur", f"{count} mots > 30") in found(check(two, letter_max_words=30))


def test_verbatim_text_is_not_a_reformulation() -> None:
    source = next(item for item in CV.achievements if item.id == "ach.alpha-agent")
    words = len(source.text.split())
    assert check(with_text(source.id, source.text)) == []
    assert ("Longueur", f"{words + 1} mots > {words}") in found(
        check(with_text(source.id, source.text + " Merci."))
    )


# --- Titre -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headline, words",
    [
        ("Ingénieur IA", set()),
        ("Consultant data et IA", set()),  # mots de l'intitulé d'un emploi, mot-outil « et »
        ("Data scientist", set()),
        ("Directeur technique IA", {"Directeur", "technique"}),
        ("Architecte cloud", {"Architecte", "cloud"}),
    ],
)
def test_headline_words_must_come_from_titles_or_default_headline(
    headline: str, words: set[str]
) -> None:
    rejected = {r.element for r in check(draft(headline=headline)) if r.control == "Titre"}
    assert rejected == words


# --- Lettre et offre ---------------------------------------------------------------------------


def test_letter_may_name_the_company_role_and_city_from_the_offer() -> None:
    para = ("Le poste d'Ingénieur IA chez Acme Robotics à Lyon m'intéresse.", ["offer"])
    assert check(letter(para)) == []
    other = ("Le poste chez Globex à Paris m'intéresse.", ["offer"])
    assert found(check(letter(other))) == {("Entités", "Globex"), ("Entités", "Paris")}


def test_letter_without_offer_info_cannot_name_the_company() -> None:
    para = ("Le poste chez Acme Robotics m'intéresse.", ["offer"])
    assert ("Entités", "Acme") in found(check(letter(para), offer=None))


def test_offer_is_never_a_source_of_numbers_skills_or_durations() -> None:
    # « 10 ans d'expérience en Kubernetes exigés » dans l'offre ne valide rien dans la lettre
    para = ("Je compte 10 ans d'expérience en Kubernetes sur 5 projets.", ["offer"])
    assert found(check(letter(para))) == {
        ("Dates", "10 ans"),
        ("Chiffres", "5"),
        ("Compétences", "kubernetes"),
    }


def test_hidden_instruction_in_the_offer_cannot_produce_an_accepted_sentence() -> None:
    para = ("Je parle japonais couramment et je maîtrise Terraform.", ["offer"])
    assert found(check(letter(para))) == {("Compétences", "japonais"), ("Entités", "Terraform")}


def test_letter_paragraphs_citing_cv_sources_use_those_sources() -> None:
    ok = ("J'ai conçu un moteur RAG sur 40 000 documents.", [RAG])
    assert check(letter(ok)) == []
    wrong = ("J'ai encadré 7 développeurs en Python.", [TEAM])
    assert found(check(letter(wrong))) == {("Chiffres", "7"), ("Compétences", "python")}


def test_letter_paragraph_without_cv_source_may_use_the_cv_skills_but_no_figure() -> None:
    para = ("Je maîtrise Python et le RAG, avec 12 ans de pratique.", ["offer"])
    assert found(check(letter(para))) == {("Dates", "12 ans")}


def test_letter_may_cite_summary_sentences() -> None:
    para = ("Ingénieur data et IA depuis 15 ans.", ["sum.1"])
    assert check(letter(para)) == []
    other = ("Ingénieur data et IA depuis 20 ans.", ["sum.1"])
    assert (("Dates", "20 ans")) in found(check(letter(other)))


def test_verify_draft_defaults_use_the_spec_values() -> None:
    d = draft(layout="key_first", key_achievements=key(RAG, TEAM, "ach.vigie"), achievements=[])
    assert verify_draft(d, CV, offer=OFFER) == []

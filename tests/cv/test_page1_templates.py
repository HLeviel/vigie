"""Modèles de la page 1 (spec cv 1.4, sections 3, 5, 6, 7 et 17), étape 7 bis (b) : lignes
d'expérience, formation et certifications choisies par `id`, condensation libre."""

import io
from typing import Any

import pytest
from pypdf import PdfReader

from tests.cv.make_helpers import offer
from tests.cv.test_points_layout import draft_of
from tests.cv.test_select import ranked
from tests.cv.verify_helpers import CV, OFFER, check, draft, found, with_text
from vigie.career.source import Certification, CvSource
from vigie.cv.config import CvConfig
from vigie.cv.context import build_context
from vigie.cv.draft_render import LAYOUT_CONTROL, plan_draft, render_draft, to_markdown
from vigie.cv.measure import LinesCache, measure
from vigie.cv.render import RenderError, reference_page1
from vigie.cv.schema import Draft, LlmDraft, draft_json_schema, llm_draft_response_schema
from vigie.cv.select import base_draft, select_base
from vigie.cv.verify import verify_draft
from vigie.cv.verify.checks import MODELS, PINS, SOURCES, summary_limit

RAG = "ach.alpha-rag"
AGENT = "ach.alpha-agent"
XP = CV.experience[0]


def flat(text: str) -> str:
    return " ".join(text.split())


def page1_text(pdf: bytes) -> str:
    return flat(PdfReader(io.BytesIO(pdf)).pages[0].extract_text() or "")


def line(text: str, *sources: str) -> dict[str, Any]:
    return {"text": text, "sources": list(sources)}


def rendered(d: Draft, cv: CvSource = CV, **options: Any) -> Any:
    options.setdefault("cache", LinesCache(None))
    return render_draft(d, cv, verify_draft(d, cv, offer=OFFER), **options)


# --- schéma et configuration ------------------------------------------------------------


def test_the_draft_has_the_template_fields_all_required_and_in_the_llm_schema() -> None:
    for model in (Draft, LlmDraft):
        assert {"experience", "education", "certifications"} <= set(model.model_fields)
        assert all(f.is_required() for f in model.model_fields.values())
    schema = llm_draft_response_schema()
    assert {"experience", "education", "certifications"} <= set(schema["required"])
    assert "$ref" not in str(schema) and "$defs" not in str(schema)
    assert "experience" in draft_json_schema()["properties"]


def test_experience_max_defaults_to_four_and_must_be_positive() -> None:
    assert CvConfig().experience_max == 4
    with pytest.raises(ValueError, match="experience_max"):
        CvConfig(experience_max=0)


# --- vérificateur : lignes d'expérience -----------------------------------------------------------


def test_a_verbatim_template_line_is_accepted_in_both_languages() -> None:
    assert check(draft()) == []
    assert XP.text_en is not None
    assert check(draft(experience=[line(XP.text_en, XP.id)])) == []


def test_experience_lines_cite_known_sources_never_theoffer() -> None:
    d = draft(experience=[line("Texte.", "xp.inconnu", "offer", "job.inconnu")])
    assert {("Sources", "xp.inconnu"), ("Sources", "offer"), ("Sources", "job.inconnu")} <= found(
        check(d)
    )
    assert not [r for r in check(draft(experience=[line("Texte", RAG)])) if r.control == SOURCES]


def test_a_line_needs_at_least_one_source() -> None:
    with pytest.raises(ValueError, match="sources"):
        draft(experience=[line("Texte")])


def test_the_number_of_lines_is_bounded_by_experience_max_and_never_empty() -> None:
    two = [line(XP.text, XP.id), line(CV.experience[1].text, CV.experience[1].id)]
    assert check(draft(experience=two)) == []
    assert (MODELS, "2 > 1") in found(check(draft(experience=two), experience_max=1))
    assert (MODELS, "aucune ligne") in found(check(draft(experience=[])))


def test_without_templates_in_the_cv_no_experience_line_is_accepted() -> None:
    bare = CV.model_copy(update={"experience": []})
    assert verify_draft(draft(experience=[]), bare, offer=OFFER) == []
    rejected = verify_draft(draft(experience=[line("Texte", RAG)]), bare, offer=OFFER)
    assert (MODELS, "1 > 0") in found(rejected)


def test_a_generated_line_has_at_most_25_words_but_a_long_template_may_be_copied() -> None:
    long_text = "Moteur RAG " + "rapide " * 24
    assert ("Longueur", "26 mots > 25") in found(check(draft(experience=[line(long_text, RAG)])))
    template = XP.model_copy(update={"id": "xp.long", "text": " ".join(["rapide"] * 30)})
    cv = CV.model_copy(update={"experience": [template]})
    verbatim = draft(experience=[line(template.text, "xp.long")])
    assert [
        r for r in verify_draft(verbatim, cv, offer=OFFER) if r.path.startswith("experience")
    ] == []


def test_a_generated_line_is_checked_against_all_its_sources() -> None:
    clean = draft(experience=[line("Déploiement auprès de 25 techniciens", AGENT)])
    assert [r for r in check(clean) if r.path.startswith("experience")] == []
    invented = draft(experience=[line("Déploiement auprès de 99 techniciens", AGENT)])
    assert ("Chiffres", "99") in found(check(invented))
    skill = draft(experience=[line("Moteur RAG avec kubernetes", RAG)])
    assert ("Compétences", "kubernetes") in found(check(skill))


def test_a_line_may_cite_a_job_and_borrows_its_years_and_employer() -> None:
    cited = draft(experience=[line("Consultant data et IA depuis 2019", "job.freelance")])
    assert [r for r in check(cited) if r.path.startswith("experience")] == []
    wrong = draft(experience=[line("Consultant data et IA depuis 2018", "job.freelance")])
    assert ("Dates", "2018") in found(check(wrong))


def test_the_unknown_year_of_a_job_is_not_a_source() -> None:
    d = draft(experience=[line("Data scientist dès 1970", "job.modele")])
    assert ("Dates", "1970") in found(check(d))


def test_the_summary_may_cite_achievements_and_jobs_too() -> None:
    d = draft(summary=[{"text": "Déploiement auprès de 25 techniciens.", "sources": [AGENT]}])
    assert [r for r in check(d) if r.path.startswith("summary")] == []
    bad = draft(summary=[{"text": "Déploiement auprès de 26 techniciens.", "sources": [AGENT]}])
    assert ("Chiffres", "26") in found(check(bad))


def test_experience_lines_count_for_the_gaps() -> None:
    d = draft(gaps=["terraform"], experience=[line("Moteur RAG avec terraform", RAG)])
    assert ("gaps", "terraform") in found(check(d))


# --- vérificateur : formation et certifications ---------------------------------------------------


def test_education_and_certifications_are_chosen_by_known_id_once() -> None:
    d = draft(education=["edu.1", "edu.9", "edu.1"], certifications=["cert.9", "edu.1"])
    assert found(check(d)) == {
        (SOURCES, "edu.9"),
        (SOURCES, "edu.1"),
        (SOURCES, "cert.9"),
        (PINS, "cert.1"),  # la certification épinglée manque aussi
    }
    assert check(draft(education=["edu.1"], certifications=["cert.1"])) == []


def test_a_draft_that_omits_a_pinned_education_or_certification_is_rejected() -> None:
    d = draft(education=["edu.2"], certifications=[])
    assert {(PINS, "edu.1"), (PINS, "cert.1")} <= found(check(d))
    assert not [r for r in check(draft(education=["edu.1"])) if r.control == PINS]


def test_the_pin_rejection_names_the_path_and_the_id() -> None:
    rejections = [r for r in check(draft(education=[], certifications=[])) if r.control == PINS]
    assert {(r.path, r.element) for r in rejections} == {
        ("education", "edu.1"),
        ("certifications", "cert.1"),
    }


# --- vérificateur : condensation libre ------------------------------------------------------------


def test_a_condensation_may_be_short_but_never_longer_than_its_sources() -> None:
    source = next(item for item in CV.achievements if item.id == AGENT)
    short = "Assistant LLM déployé sur AWS auprès de 25 techniciens."
    assert [r for r in check(with_text(AGENT, short)) if r.control == "Longueur"] == []
    limit = summary_limit(source)
    longer = " ".join(["mot"] * (limit + 3))
    assert ("Longueur", f"{limit + 3} mots > {limit}") in found(check(with_text(AGENT, longer)))


def test_an_english_translation_is_measured_against_the_longest_source_text() -> None:
    plain = next(item for item in CV.achievements if item.summary_en is None)
    limit = summary_limit(plain)
    translated = " ".join(["word"] * limit)
    assert [r for r in check(with_text(plain.id, translated)) if r.control == "Longueur"] == []
    assert ("Longueur", f"{limit + 1} mots > {limit}") in found(
        check(with_text(plain.id, translated + " word"))
    )


# --- sans LLM : le brouillon de base ------------------------------------------------------------


def base(language: str = "fr") -> Draft:
    result = measure(CV, "fr")
    ids = [item.id for item in CV.achievements]
    selection = select_base(CV, result, ranked(ids), order="recent_first", key_max=3)
    return base_draft(CV, offer(), language, selection, ranked(ids), key_max=3)


def test_the_base_draft_carries_every_template_and_all_education() -> None:
    d = base()
    assert [(e.text, e.sources) for e in d.experience] == [
        (item.text, [item.id]) for item in CV.experience
    ]
    assert d.education == ["edu.1", "edu.2"] and d.certifications == ["cert.1"]
    assert verify_draft(d, CV, offer=OFFER) == []


def test_the_base_draft_uses_the_english_text_of_the_lines_when_it_exists() -> None:
    english = base("en")
    assert english.experience[0].text == XP.text_en
    assert english.experience[1].text == CV.experience[1].text  # pas de text_en : français
    assert verify_draft(english, CV, offer=OFFER) == []


def test_the_base_draft_of_a_cv_without_templates_has_empty_lists() -> None:
    bare = CV.model_copy(update={"experience": [], "education": [], "certifications": []})
    ids = [item.id for item in bare.achievements]
    selection = select_base(bare, measure(bare, "fr"), ranked(ids), order="recent_first", key_max=3)
    d = base_draft(bare, offer(), "fr", selection, ranked(ids), key_max=3)
    assert (d.experience, d.education, d.certifications) == ([], [], [])


# --- rendu ------------------------------------------------------------


def test_the_chosen_experience_lines_and_education_are_the_only_ones_shown() -> None:
    d = draft(
        experience=[line("Moteur RAG en production.", RAG)],
        education=["edu.1"],
        certifications=["cert.1"],
    )
    result = rendered(d)
    page = page1_text(result.pdf)
    assert "Moteur RAG en production." in page and "5 ans en conception" not in page
    assert "Diplôme d'ingénieur" in page and "Baccalauréat" not in page
    markdown = result.markdown
    assert "- Moteur RAG en production." in markdown and "Baccalauréat" not in markdown
    report = result.report
    assert report["experience"] == [{"text": "Moteur RAG en production.", "sources": [RAG]}]
    assert (report["education"], report["certifications"]) == (["edu.1"], ["cert.1"])
    assert report["fallbacks"]["experience"] is False


def test_pinned_education_and_certifications_are_added_back_and_shown_in_cv_order() -> None:
    d = draft(education=["edu.2"], certifications=[])
    result = render_draft(d, CV, [], cache=LinesCache(None))
    assert result.report["education"] == ["edu.1", "edu.2"]
    assert result.report["certifications"] == ["cert.1"]
    page = page1_text(result.pdf)
    assert page.index("Diplôme d'ingénieur") < page.index("Baccalauréat")


def test_an_unknown_or_rejected_education_id_is_dropped_not_rendered() -> None:
    d = draft(education=["edu.9", "edu.1", "edu.1"])
    result = rendered(d)
    assert result.report["education"] == ["edu.1"]


def test_a_rejected_experience_line_brings_back_every_template() -> None:
    d = draft(experience=[line("Plus de 99 projets", RAG), line("Moteur RAG.", RAG)])
    result = rendered(d)
    assert [e["sources"] for e in result.report["experience"]] == [["xp.prod"], ["xp.ia"]]
    assert result.report["fallbacks"]["experience"] is True
    page = page1_text(result.pdf)
    assert "99" not in page and "12 ans en développement" in page and "5 ans en conception" in page


def test_too_many_or_no_experience_lines_bring_back_the_templates() -> None:
    many = draft(experience=[line(XP.text, XP.id)] * 3)
    result = render_draft(
        many, CV, verify_draft(many, CV, offer=OFFER, experience_max=2), cache=LinesCache(None)
    )
    assert result.report["fallbacks"]["experience"] is True
    empty = render_draft(draft(experience=[]), CV, [], cache=LinesCache(None))
    assert empty.report["fallbacks"]["experience"] is True and len(empty.report["experience"]) == 2


def test_the_experience_language_follows_the_draft() -> None:
    d = draft(language="en", experience=[line(XP.text_en or "", XP.id)])
    assert "12 years building tested" in page1_text(rendered(d).pdf)


def test_the_plan_keeps_the_sources_of_each_kept_line() -> None:
    d = draft(experience=[line("Moteur RAG.", RAG, "xp.ia")])
    plan = plan_draft(d, CV, [], key_max=3, letter_max_words=250)
    assert plan.experience_sources == ((RAG, "xp.ia"),)
    assert plan.page1.experience == ("Moteur RAG.",)


def test_the_markdown_of_the_reference_page_lists_the_whole_selection() -> None:
    markdown = to_markdown(CV, "fr", reference_page1(CV), [])
    assert "Baccalauréat scientifique" in markdown and "AWS Certified Exemple" in markdown


# --- rendu : page 1 qui déborde (échec fermé) -----------------------------------------------------


def long_lines(count: int = 4) -> list[dict[str, Any]]:
    return [line("Moteur RAG " + "rapide " * 24, RAG) for _ in range(count)]


def test_generated_lines_that_overflow_page_one_are_replaced_by_the_templates() -> None:
    huge = [line("Moteur RAG " + "rapide " * 24 + "fin", RAG) for _ in range(60)]
    d = draft(experience=huge)
    result = render_draft(d, CV, [], cache=LinesCache(None))
    assert result.report["page1"] == "modèles"
    assert ("page1", LAYOUT_CONTROL, "déborde") in {
        (r.path, r.control, r.element) for r in result.rejections
    }
    assert "12 ans en développement" in page1_text(result.pdf)
    assert result.report["experience"][0]["sources"] == ["xp.prod"]
    assert len(PdfReader(io.BytesIO(result.pdf)).pages) == 2


def many_certifications(count: int, pinned: int = 1) -> CvSource:
    items = [
        Certification(
            id=f"cert.n{n}", name=f"Certification numéro {n}", year=2000 + n % 20
        ).model_copy(update={"pin": n < pinned})
        for n in range(count)
    ]
    return CV.model_copy(update={"certifications": items})


def test_unpinned_certifications_are_dropped_least_relevant_first_when_page_one_overflows() -> None:
    cv = many_certifications(60)
    ids = [c.id for c in cv.certifications]
    d = draft_of(cv, education=["edu.1", "edu.2"], certifications=ids)
    result = render_draft(d, cv, [], cache=LinesCache(None))
    kept = result.report["certifications"]
    assert result.report["page1"] == "référence réduite"
    assert kept[0] == "cert.n0" and len(kept) < len(ids)
    assert kept == ids[: len(kept)]  # les dernières citées sont parties les premières
    assert len(PdfReader(io.BytesIO(result.pdf)).pages) == 2


def test_dropping_goes_through_education_too_and_stops_at_the_pinned_ones() -> None:
    cv = many_certifications(60, pinned=60)  # tout est épinglé : rien ne peut partir
    d = draft_of(cv, education=["edu.1", "edu.2"], certifications=[c.id for c in cv.certifications])
    with pytest.raises(RenderError, match="page 1"):
        render_draft(d, cv, [], cache=LinesCache(None))


def test_education_is_dropped_after_the_certifications() -> None:
    education = [
        CV.education[1].model_copy(update={"id": f"edu.n{n}", "pin": False}) for n in range(55)
    ]
    cv = CV.model_copy(update={"education": education})
    d = draft_of(cv, education=[e.id for e in education], certifications=["cert.1"])
    result = render_draft(d, cv, [], cache=LinesCache(None))
    assert result.report["certifications"] == ["cert.1"]
    assert 0 < len(result.report["education"]) < len(education)


# --- contexte ------------------------------------------------------------


def test_the_context_gives_the_template_constraints_and_no_fixed_word_limit() -> None:
    result = measure(CV, "fr")
    ids = [item.id for item in CV.achievements]
    selection = select_base(CV, result, ranked(ids), order="recent_first", key_max=3)
    context = build_context(
        offer=offer(),
        cv=CV,
        cv_cfg=CvConfig(experience_max=3),
        language="fr",
        measures=result,
        relevance=ranked(ids),
        selection=selection,
        evaluation=None,
        score=None,
    )
    constraints = context["constraints"]
    assert constraints["experience_max"] == 3 and constraints["experience_max_words"] == 25
    assert "reformulation_max_words" not in constraints
    assert [e["id"] for e in context["experience"]] == ["xp.prod", "xp.ia"]


def test_page_one_ladder_follows_the_spec_without_a_bold_step() -> None:
    """Spec cv 7 : lignes générées remplacées par le modèle, puis formations et certifications
    non épinglées retirées. Aucun palier « page 1 sans gras »."""
    from vigie.cv.fail_closed import page1_candidates

    d = draft(experience=[line("Moteur RAG rapide", RAG)])
    plan = plan_draft(d, CV, [], key_max=3, letter_max_words=250)
    ladder = page1_candidates(plan.page1, CV, (("certifications", "cert.n0"),))
    names = [name for name, _ in ladder]
    assert names[:3] == ["brouillon", "modèles", "référence"]
    assert "sans gras" not in names
    assert ladder[1][1].experience is None
    assert ladder[1][1].bold_jobs == plan.page1.bold_jobs  # le gras du brouillon est conservé

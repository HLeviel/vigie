"""Épingles (`pin`) et activités (spec cv 1.4, sections 3, 7, 8 et 17), étape 7 bis (a)."""

import io
import json
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from tests.cv.make_helpers import CV_RELEVANCE, invoke, offer, prepare_environment
from tests.cv.test_config_and_cli import write_config
from tests.cv.test_points_layout import HEAD, TEXTS, draft_of
from tests.cv.test_select import ranked
from tests.cv.test_source import MINIMAL
from tests.cv.verify_helpers import CV, EXAMPLE_CV, draft, pick
from vigie.career.source import CvSource, CvSourceError, load_cv_text
from vigie.cv.context import build_context
from vigie.cv.draft_render import check_layout, render_draft, to_markdown
from vigie.cv.measure import measure
from vigie.cv.render import RenderError, full_cv_pdf, page1_fits, reference_page1
from vigie.cv.select import base_draft, select_base
from vigie.cv.verify import verify_draft
from vigie.cv.verify.checks import PINS
from vigie.radar.cli import root

LAST = "ach.modele-nlp"  # le moins pertinent des cas construits ci-dessous
ALL_IDS = [item.id for item in CV.achievements]


def flat_pages(pdf: bytes) -> list[str]:
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf)).pages]


def pinned_cv(*ids: str, base: CvSource = CV) -> CvSource:
    items = [a.model_copy(update={"pin": a.id in ids}) for a in base.achievements]
    return base.model_copy(update={"achievements": items})


def without_activities() -> CvSource:
    return CV.model_copy(update={"activities": []})


# --- schéma et empreinte -------------------------------------------------------------------------


def test_pin_defaults_to_false_and_is_a_real_boolean() -> None:
    cv = load_cv_text(MINIMAL)
    assert cv.achievements[0].pin is False and cv.pinned_achievements() == []
    pinned = load_cv_text(MINIMAL.replace('title: "Un titre"', 'pin: true\n    title: "Un titre"'))
    assert pinned.pinned_achievements() == ["ach.a"]
    for bad in ('pin: "true"', "pin: 1", 'pin: "oui"'):
        with pytest.raises(CvSourceError):
            load_cv_text(MINIMAL.replace('title: "Un titre"', f'{bad}\n    title: "Un titre"'))


def test_education_and_certifications_accept_pins() -> None:
    assert [e.pin for e in CV.education] == [True, False]
    assert [c.pin for c in CV.certifications] == [True]
    text = MINIMAL + "education: [{id: e, degree: D, school: S, year: 2010, pin: true}]\n"
    assert load_cv_text(text).education[0].pin is True
    with pytest.raises(CvSourceError):
        load_cv_text(MINIMAL + "education: [{id: e, degree: D, school: S, year: 2010, pin: 'x'}]\n")
    with pytest.raises(CvSourceError):
        load_cv_text(MINIMAL + "certifications: [{id: c, name: N, year: 2010, pin: 2}]\n")


def test_pins_and_activities_are_part_of_the_hash_but_absent_ones_change_nothing() -> None:
    base = load_cv_text(MINIMAL).cv_hash
    explicit = (
        MINIMAL.replace('title: "Un titre"', 'pin: false\n    title: "Un titre"')
        + "activities: []\n"
    )
    assert load_cv_text(explicit).cv_hash == base  # CV existant : empreinte inchangée
    pinned = load_cv_text(MINIMAL.replace('title: "Un titre"', 'pin: true\n    title: "Un titre"'))
    assert pinned.cv_hash != base
    with_activity = load_cv_text(MINIMAL + 'activities: [{id: act.a, text: "Voile"}]\n')
    assert with_activity.cv_hash != base
    changed = load_cv_text(MINIMAL + 'activities: [{id: act.a, text: "Photo"}]\n')
    assert changed.cv_hash != with_activity.cv_hash


def test_activities_are_optional_with_unique_ids_and_cleaned_texts() -> None:
    assert load_cv_text(MINIMAL).activities == []
    assert [a.id for a in CV.activities] == ["act.voile", "act.photo"]
    assert CV.activities[0].text_en and CV.activities[1].text_en is None
    cv = load_cv_text(MINIMAL + 'activities: [{id: act.a, text: "  Voile   hauturière "}]\n')
    assert cv.activities[0].text == "Voile hauturière"
    for bad in ("{id: act.a, text: ''}", "{id: act.a, text: x, extra: 1}"):
        with pytest.raises(CvSourceError):
            load_cv_text(MINIMAL + f"activities: [{bad}]\n")
    with pytest.raises(CvSourceError, match="identifiants non uniques"):
        load_cv_text(MINIMAL + 'activities: [{id: job.a, text: "Voile"}]\n')


# --- budget de la page 2 ----------------------------------------------------------------------


def test_activities_are_deducted_from_the_budget_before_any_selection() -> None:
    with_act, none = measure(CV, "fr").budget, measure(without_activities(), "fr").budget
    assert none.reserved_pt == 0 and none.available_pt == none.body_pt
    assert with_act.reserved_pt > 0 and with_act.body_pt == none.body_pt
    assert with_act.lines < none.lines
    # le titre et au moins une ligne de texte
    assert with_act.reserved_pt >= with_act.title_pt


def test_the_budget_follows_the_displayed_activities_in_each_language() -> None:
    long = {"id": "act.x", "text": "mot " * 150}
    cv = CV.model_copy(update={"activities": [type(CV.activities[0])(**long)]})
    assert measure(cv, "fr").budget.reserved_pt > measure(CV, "fr").budget.reserved_pt * 2


def test_the_base_selection_with_activities_still_fits_on_two_pages() -> None:
    result = measure(CV, "fr")
    selection = select_base(CV, result, ranked(ALL_IDS), order="recent_first", key_max=3)
    base = base_draft(CV, offer(), "fr", selection, ranked(ALL_IDS), key_max=3)
    assert check_layout(base, CV) == []
    rendered = render_draft(base, CV, [])
    assert len(PdfReader(io.BytesIO(rendered.pdf)).pages) == 2
    assert rendered.report["layout_rejections"] == 0


# --- rendu des activités -----------------------------------------------------------------------


def test_activities_close_page_two_in_french_and_english() -> None:
    selection = select_base(CV, measure(CV, "fr"), ranked(ALL_IDS), order="recent_first", key_max=3)
    base = base_draft(CV, offer(), "fr", selection, ranked(ALL_IDS), key_max=3)
    fr = flat_pages(render_draft(base, CV, []).pdf)[1]
    assert fr.endswith("ACTIVITÉS Voile hauturière · Photographie")
    base_en = base.model_copy(update={"language": "en"})
    en = flat_pages(render_draft(base_en, CV, []).pdf)[1]
    assert en.endswith("INTERESTS Offshore sailing · Photographie")  # `text_en` sinon le texte
    assert fr.index("Direction technique") < fr.index("ACTIVITÉS")  # après les accomplissements


def test_full_cv_ends_with_the_activities_and_none_means_no_section() -> None:
    assert flat_pages(full_cv_pdf(CV, "fr"))[-1].endswith("Voile hauturière · Photographie")
    assert "ACTIVITÉS" not in " ".join(flat_pages(full_cv_pdf(without_activities(), "fr")))


def test_markdown_and_report_carry_the_activities_verbatim() -> None:
    selection = select_base(CV, measure(CV, "fr"), ranked(ALL_IDS), order="recent_first", key_max=3)
    base = base_draft(CV, offer(), "fr", selection, ranked(ALL_IDS), key_max=3)
    rendered = render_draft(base, CV, [])
    assert rendered.markdown.rstrip().endswith("## Activités\n\nVoile hauturière · Photographie")
    assert rendered.report["activities"] == ["Voile hauturière", "Photographie"]
    plain = render_draft(base, without_activities(), [])
    assert "Activités" not in plain.markdown and plain.report["activities"] == []
    english = to_markdown(CV, "en", reference_page1(CV), [])
    assert english.rstrip().endswith("## Interests\n\nOffshore sailing · Photographie")


def test_activities_wrap_between_items_never_inside_one() -> None:
    items = ", ".join(f"{{id: act.{n}, text: 'Activité numéro {n} longue'}}" for n in range(12))
    cv = load_cv_text(HEAD + f"activities: [{items}]\n")
    page = flat_pages(full_cv_pdf(cv, "fr"))[-1]
    for number in range(12):
        assert f"Activité numéro {number} longue" in page  # chaque élément reste d'un seul tenant
    raw = [p.extract_text() or "" for p in PdfReader(io.BytesIO(full_cv_pdf(cv, "fr"))).pages][-1]
    assert len([line for line in raw.splitlines() if "Activité" in line]) >= 2  # retour à la ligne


# --- contexte ----------------------------------------------------------------------------------


def test_context_marks_pins_lists_education_and_never_sends_activities() -> None:
    from tests.cv.make_helpers import offer as make

    cv = pinned_cv("ach.exemple-team")
    result = measure(cv, "fr")
    selection = select_base(cv, result, ranked(ALL_IDS), order="recent_first", key_max=3)
    from vigie.cv.config import CvConfig

    context = build_context(
        offer=make(),
        cv=cv,
        cv_cfg=CvConfig(source=EXAMPLE_CV),
        language="fr",
        measures=result,
        relevance=ranked(ALL_IDS),
        selection=selection,
        evaluation=None,
        score=None,
    )
    pins = {a["id"]: a["pinned"] for a in context["achievements"]}
    assert pins["ach.exemple-team"] is True and sum(pins.values()) == 1
    assert [(e["id"], e["pinned"]) for e in context["education"]] == [
        ("edu.1", True),
        ("edu.2", False),
    ]
    assert context["certifications"][0] == {
        "id": "cert.1",
        "name": "AWS Certified Exemple",
        "year": 2024,
        "pinned": True,
    }
    assert context["education"][1]["year"] == "année non renseignée"
    text = json.dumps(context, ensure_ascii=False)
    for private in ("Voile", "Photographie", "Offshore", "act.voile", "1970"):
        assert private not in text
    assert "activities" not in context


# --- sélection sans LLM ------------------------------------------------------------------------


def base_ids(cv: CvSource, order: list[str]) -> tuple[list[str], Any]:
    selection = select_base(cv, measure(cv, "fr"), ranked(order), order="recent_first", key_max=3)
    return [*selection.key, *selection.others], selection


def test_a_pinned_achievement_is_selected_even_when_it_is_the_least_relevant() -> None:
    order = [i for i in ALL_IDS if i != LAST] + [LAST]
    chosen, selection = base_ids(pinned_cv(LAST), order)
    assert LAST in chosen and chosen.count(LAST) == 1
    base = base_draft(pinned_cv(LAST), offer(), "fr", selection, ranked(order), key_max=3)
    assert check_layout(base, pinned_cv(LAST)) == []  # et la sélection tient sur deux pages


def test_pinned_achievements_survive_the_key_section() -> None:
    order = list(reversed(ALL_IDS))  # les plus anciens sont les plus pertinents : section clé
    chosen, selection = base_ids(pinned_cv(), order)
    assert selection.layout == "key_first"
    cv = pinned_cv("ach.alpha-rag", LAST)
    chosen, selection = base_ids(cv, order)
    assert {"ach.alpha-rag", LAST} <= set(chosen)
    assert selection.layout == "key_first"
    assert (
        check_layout(base_draft(cv, offer(), "fr", selection, ranked(order), key_max=3), cv) == []
    )


def block_cv(count: int, pinned: int, size: int = 6) -> CvSource:
    rows = "".join(
        f"  - {{id: a{n}, job: j, start: '{2010 + n}-01', title: 'Titre {n}', "
        f"summary: '{TEXTS[size]}', pin: {str(n < pinned).lower()}}}\n"
        for n in range(count)
    )
    return load_cv_text(HEAD.replace("2020-01", "2005-01") + "achievements:\n" + rows)


def tight_blocks() -> tuple[CvSource, int]:
    """Nombre de blocs identiques qui tiennent avec un titre de section mais pas avec deux."""
    for size in sorted(TEXTS):
        result = measure(block_cv(1, 0, size), "fr")
        height = [result.heights["a0"]]
        for count in range(1, 40):
            if not result.budget.fits(height * count, 1):
                break
            if not result.budget.fits(height * count, 2):
                return block_cv(count, count, size), count
    raise AssertionError("aucune taille de bloc ne sature la page")


def test_pinned_blocks_that_leave_no_room_for_a_second_title_drop_the_key_section() -> None:
    cv, count = tight_blocks()
    order = [f"a{n}" for n in range(count)]  # le plus ancien est le plus pertinent
    chosen, selection = base_ids(cv, order)
    assert selection.layout == "chronological" and selection.key == ()
    assert sorted(chosen) == sorted(f"a{n}" for n in range(count))


# --- vérificateur : contrôle « Épingles » ------------------------------------------------------


def verified(cv: CvSource, **changes: Any) -> set[tuple[str, str, str]]:
    return {(r.path, r.control, r.element) for r in verify_draft(draft(**changes), cv)}


def test_a_draft_that_omits_a_pinned_achievement_is_rejected() -> None:
    cv = pinned_cv("ach.exemple-team")
    assert ("achievements", PINS, "ach.exemple-team") in verified(cv)
    kept = [pick("ach.exemple-team")]
    assert not {r for r in verified(cv, achievements=kept) if r[1] == PINS}
    key = draft(layout="key_first", key_achievements=kept, achievements=[])
    assert not [r for r in verify_draft(key, cv) if r.control == PINS]
    condensed = [pick("ach.exemple-team", summary="Encadrement de 4 développeurs.")]
    assert not {r for r in verified(cv, achievements=condensed) if r[1] == PINS}
    assert not {r for r in verified(CV) if r[1] == PINS}  # sans épingle, aucun rejet


def test_the_verifier_rejection_names_the_id_never_a_sentence() -> None:
    (rejection,) = [
        r for r in verify_draft(draft(), pinned_cv("ach.exemple-team")) if r.control == PINS
    ]
    assert (rejection.path, rejection.element) == ("achievements", "ach.exemple-team")


# --- rendu : échec fermé ----------------------------------------------------------------------


def full_draft(cv: CvSource) -> Any:
    return draft_of(cv, achievements=[pick(i.id) for i in cv.achievements])


def test_a_pinned_achievement_omitted_by_the_draft_is_added_back_with_its_source_text() -> None:
    cv = pinned_cv("ach.exemple-team")
    d = draft_of(cv, achievements=[pick("ach.alpha-rag")])
    rendered = render_draft(d, cv, [])
    ids = {a["id"]: a["reformulated"] for a in rendered.report["achievements"]}
    assert ids == {"ach.alpha-rag": False, "ach.exemple-team": False}
    assert rendered.report["pinned"] == ["ach.exemple-team"]
    assert "Encadrement d'une équipe de 4 développeurs" in " ".join(flat_pages(rendered.pdf))


def test_overflow_never_removes_a_pinned_achievement() -> None:
    cv = pinned_cv(LAST, "ach.exemple-team")  # les derniers cités partiraient en premier
    d = full_draft(cv)
    rendered = render_draft(d, cv, [])
    kept = {a["id"] for a in rendered.report["achievements"]}
    assert {LAST, "ach.exemple-team"} <= kept and len(kept) < len(ALL_IDS)
    removed = [r for r in rendered.rejections if r.control == "Mise en page"]
    assert removed and all(not r.path.endswith("[16]") for r in removed)  # LAST est en dernier
    assert len(PdfReader(io.BytesIO(rendered.pdf)).pages) == 2


def test_a_pinned_achievement_may_be_condensed() -> None:
    cv = pinned_cv("ach.exemple-team")
    choices = [
        pick(i.id, summary="Encadrement de 4 développeurs." if i.pin else None)
        for i in cv.achievements
    ]
    rendered = render_draft(draft_of(cv, achievements=choices), cv, [])
    assert next(a for a in rendered.report["achievements"] if a["id"] == "ach.exemple-team")[
        "reformulated"
    ]


def test_pinned_achievements_that_cannot_fit_are_an_error_not_a_removal() -> None:
    cv = pinned_cv(*ALL_IDS)  # tout est épinglé : la page 2 déborde, rien ne peut être retiré
    with pytest.raises(RenderError, match="deux pages"):
        render_draft(full_draft(cv), cv, [])


# --- check -------------------------------------------------------------------------------------


def test_check_reports_pins_and_activities_as_counters(tmp_path: Path) -> None:
    config = write_config(
        tmp_path,
        f"cv:\n  relevance:\n    provider: embeddings\n  enabled: true\n  source: {EXAMPLE_CV}\n",
    )
    result = invoke_check(config)
    assert result.exit_code == 0, result.output
    assert (
        "épinglés : 0 accomplissement(s), 1 formation(s), 1 certification(s) ; activités : 2"
        in (result.output)
    )
    for private in ("Voile", "Photographie", "École Exemple"):
        assert private not in result.output


def invoke_check(config: Path) -> Any:
    from typer.testing import CliRunner

    return CliRunner().invoke(root, ["cv", "check", "--config", str(config)])


def write_cv(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "cv.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def example_with_pins(*ids: str) -> str:
    text = EXAMPLE_CV.read_text(encoding="utf-8")
    for item_id in ids:
        text = text.replace(f"  - id: {item_id}\n", f"  - id: {item_id}\n    pin: true\n", 1)
    return text


def test_check_accepts_pinned_achievements_that_fit_alone(tmp_path: Path) -> None:
    cv = write_cv(tmp_path, example_with_pins("ach.exemple-team", LAST))
    config = write_config(
        tmp_path, f"cv:\n  relevance:\n    provider: embeddings\n  enabled: true\n  source: {cv}\n"
    )
    result = invoke_check(config)
    assert result.exit_code == 0, result.output
    assert "épinglés : 2 accomplissement(s)" in result.output
    assert "page 2 (fr) : épinglés et activités tiennent" in result.output
    assert "page 2 (en) : épinglés et activités tiennent" in result.output


def test_check_refuses_pinned_achievements_that_do_not_fit_together(tmp_path: Path) -> None:
    cv = write_cv(tmp_path, example_with_pins(*ALL_IDS))
    config = write_config(
        tmp_path, f"cv:\n  relevance:\n    provider: embeddings\n  enabled: true\n  source: {cv}\n"
    )
    result = invoke_check(config)
    assert result.exit_code == 1 and "épinglés ne tiennent pas seuls" in result.output
    assert "Alpha" not in result.output


def test_check_without_pins_or_activities_prints_no_pin_line(tmp_path: Path) -> None:
    config = write_config(
        tmp_path,
        CV_RELEVANCE + f"  enabled: true\n  source: {write_cv(tmp_path, MINIMAL)}\n",
    )
    result = invoke_check(config)
    assert result.exit_code == 0 and "épinglés" not in result.output


def test_page_one_still_fits_with_the_full_education_and_certifications() -> None:
    assert page1_fits(CV, "fr") and page1_fits(CV, "en")


# --- make --no-llm ------------------------------------------------------------------------------


def test_make_no_llm_keeps_every_pinned_achievement_and_ends_with_the_activities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = write_cv(tmp_path, example_with_pins(LAST))
    env = prepare_environment(tmp_path, monkeypatch, cv_extra=f"  source: {cv}\n")
    result = invoke(env, "make", str(env["offers"][0].uid), "--no-llm")
    assert result.exit_code == 0, result.output
    out = tmp_path / "out" / "cv"
    report = json.loads((out / "rapport.json").read_text(encoding="utf-8"))
    assert LAST in {a["id"] for a in report["achievements"]} and report["pinned"] == [LAST]
    assert report["activities"] == ["Voile hauturière", "Photographie"]
    pdf = next(out.glob("cv-*.pdf")).read_bytes()
    assert flat_pages(pdf)[1].endswith("ACTIVITÉS Voile hauturière · Photographie")
    assert next(out.glob("cv-*.md")).read_text(encoding="utf-8").rstrip().endswith("Photographie")

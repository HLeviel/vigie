from datetime import UTC, datetime

from tests.cv.make_helpers import OFFER_DESCRIPTION, offer
from tests.cv.test_points_layout import TEXTS, cv_of
from tests.cv.verify_helpers import CV, OFFER
from tests.match.fakes import FakeEmbedder
from vigie.career.source import CvSource, load_cv_text
from vigie.cv.draft_render import check_layout, render_draft
from vigie.cv.measure import measure
from vigie.cv.relevance import Relevance, embeddings_relevance
from vigie.cv.select import Selection, base_draft, chronological, knapsack, select_base
from vigie.cv.verify import verify_draft
from vigie.match.config import WeightsConfig
from vigie.match.store import EmbeddingStore
from vigie.radar.store import Store

NOW = datetime(2026, 12, 7, tzinfo=UTC)
HEAD = (
    "identity: {name: A, headline: B}\ncareer: [{id: j, title: T, employer: E, start: 2005-01}]\n"
)


def dated_cv(rows: list[tuple[str, str, str]]) -> CvSource:
    """Accomplissements (id, début, texte) d'un seul emploi, pour construire des cas à la main."""
    lines = "".join(
        f"  - {{id: {i}, job: j, start: '{start}', title: 'Titre {i}', summary: '{text}'}}\n"
        for i, start, text in rows
    )
    return load_cv_text(HEAD + "achievements:\n" + lines)


def ranked(order: list[str]) -> dict[str, Relevance]:
    """Pertinence décroissante dans l'ordre donné ; intitulé par défaut, puces sans pertinence."""
    return {i: Relevance(100.0 - n, n + 1, i) for n, i in enumerate(order)}


# --- sélection de base ---------------------------------------------------------------------------


def test_chronological_order_follows_cv_order_then_end_date() -> None:
    cv = dated_cv([("a", "2020-01", "x"), ("b", "2022-01", "x"), ("c", "2020-01", "x")])
    by_id = {i.id: i for i in cv.achievements}
    assert chronological(["a", "b", "c"], by_id, "recent_first")[0] == "b"
    assert chronological(["a", "b", "c"], by_id, "oldest_first")[-1] == "b"


def test_greedy_fill_skips_a_block_that_is_too_long_and_tries_the_next() -> None:
    rows = [(f"a{n}", f"20{30 - n:02d}-01", TEXTS[6]) for n in range(12)]
    rows.append(("short", "2009-01", TEXTS[3]))
    cv = dated_cv(rows)
    measures = measure(cv, "fr")
    order = [f"a{n}" for n in range(12)] + ["short"]  # le court est le moins pertinent
    selection = select_base(cv, measures, ranked(order), order="recent_first", key_max=3)
    shown = [*selection.key, *selection.others]
    assert "short" in shown  # les deux longs suivants sautés, le court trouve sa place
    assert sum(1 for i in shown if i.startswith("a")) == 9
    assert measures.budget.fits([measures.heights[i] for i in shown], 2 if selection.key else 1)


def test_everything_that_fits_is_selected_and_nothing_more() -> None:
    cv = cv_of([TEXTS[3]] * 40)
    measures = measure(cv, "fr")
    relevance = ranked([a.id for a in cv.achievements])
    selection = select_base(cv, measures, relevance, order="recent_first", key_max=3)
    shown = [*selection.key, *selection.others]
    height = measures.heights["a0"]
    capacity = max(n for n in range(1, 41) if measures.budget.fits([height] * n, 1))
    assert len(shown) >= capacity  # ce que le budget en points permet (la section clé est comprise)
    assert set(shown) == {f"a{n}" for n in range(len(shown))}  # les plus pertinents
    assert not measures.budget.fits([measures.heights[i] for i in [*shown, "a39"]], 1)


def test_key_section_is_triggered_by_a_relevant_achievement_far_down_the_page() -> None:
    # Des accomplissements récents peu pertinents, un très ancien très pertinent : en ordre
    # « du plus récent au plus ancien », ce dernier tomberait en bas de page.
    rows = [(f"r{n}", f"20{20 + n // 5:02d}-0{n % 5 + 1}", TEXTS[4]) for n in range(10)]
    rows.append(("old", "2011-01", TEXTS[4]))
    cv = dated_cv(rows)
    measures = measure(cv, "fr")
    order = ["old", *[f"r{n}" for n in range(10)]]
    selection = select_base(cv, measures, ranked(order), order="recent_first", key_max=2)
    assert selection.layout == "key_first"
    assert selection.key[0] == "old" and len(selection.key) == 2
    assert "old" not in selection.others and set(selection.key).isdisjoint(selection.others)
    shown = [*selection.key, *selection.others]
    assert measures.budget.fits([measures.heights[i] for i in shown], 2)  # second titre déduit
    assert selection.others == tuple(
        chronological(selection.others, {i.id: i for i in cv.achievements}, "recent_first")
    )


def test_no_key_section_when_the_best_achievements_are_already_at_the_top() -> None:
    rows = [(f"r{n}", f"20{20 + n // 5:02d}-0{n % 5 + 1}", TEXTS[4]) for n in range(10)]
    cv = dated_cv(rows)
    measures = measure(cv, "fr")
    best_are_recent = ranked([f"r{n}" for n in (9, 8, 7, 0, 1, 2, 3, 4, 5, 6)])
    selection = select_base(cv, measures, best_are_recent, order="recent_first", key_max=2)
    assert selection.layout == "chronological" and selection.key == ()
    # même contenu, mais l'ordre « plus ancien d'abord » met ces récents en bas : section clé
    flipped = select_base(cv, measures, best_are_recent, order="oldest_first", key_max=2)
    assert flipped.layout == "key_first" and flipped.key[0] == "r9"


def test_key_section_drops_the_least_relevant_key_items_when_two_titles_do_not_fit() -> None:
    long = TEXTS[6]
    rows = [(f"r{n}", f"20{20 + n}-01", long) for n in range(9)]
    rows += [("old1", "2011-01", long), ("old2", "2010-06", long)]
    cv = dated_cv(rows)
    measures = measure(cv, "fr")
    order = ["old1", "old2", *[f"r{n}" for n in range(9)]]
    selection = select_base(cv, measures, ranked(order), order="recent_first", key_max=3)
    shown = [*selection.key, *selection.others]
    assert measures.budget.fits([measures.heights[i] for i in shown], 2 if selection.key else 1)
    assert "old1" in selection.key


def text_of_lines(lines: int) -> str:
    """Texte d'un bloc de `lines` lignes (titre et dates compris), mesuré en une seule passe."""
    rows = [(f"w{words}", "2010-01", "mot " * words) for words in range(1, 900, 3)]
    cv = dated_cv(rows)
    measures = measure(cv, "fr")
    for item in cv.achievements:
        if measures.lines[item.id] == lines:
            return item.summary
    raise AssertionError("aucun texte de cette taille")


def test_key_section_loses_its_least_relevant_item_when_two_titles_do_not_fit() -> None:
    # Deux blocs de 29 lignes : ils tiennent avec un titre, mais pas avec deux. Le plus récent
    # (peu pertinent) passe devant ; l'ancien, très pertinent, tomberait en bas de page.
    text = text_of_lines(29)
    cv = dated_cv([("recent", "2022-01", text), ("old", "2011-01", text)])
    measures = measure(cv, "fr")
    both = [measures.heights["recent"], measures.heights["old"]]
    assert measures.budget.fits(both, 1) and not measures.budget.fits(both, 2)
    selection = select_base(
        cv, measures, ranked(["old", "recent"]), order="recent_first", key_max=2
    )
    assert (selection.layout, selection.key, selection.others) == ("key_first", ("old",), ())


# --- brouillon de base ---------------------------------------------------------------------------


def test_base_draft_is_clean_for_the_verifier_and_fits_two_pages() -> None:
    measures = measure(CV, "fr")
    from tests.cv.make_helpers import offer as make

    with Store.open(":memory:") as store:  # type: ignore[arg-type]
        relevance = embeddings_relevance(
            CV, make(), "fr", FakeEmbedder(), EmbeddingStore(store), WeightsConfig(), now=NOW
        ).by_achievement
    selection = select_base(CV, measures, relevance, order="recent_first", key_max=3)
    draft = base_draft(
        CV, make(), "fr", selection, relevance, missing_skills=["kubernetes", "python"], key_max=3
    )
    assert verify_draft(draft, CV, offer=OFFER) == []
    assert check_layout(draft, CV) == []
    rendered = render_draft(draft, CV, [])
    assert rendered.rejections == ()
    assert all(c.summary is None for c in [*draft.key_achievements, *draft.achievements])
    assert draft.gaps == ["kubernetes"]  # python figure déjà dans le CV : jamais une lacune
    assert draft.headline == CV.identity.headline and draft.letter == []
    assert set(draft.highlights.terms) == {"santé", "industrie"}  # secteurs cités par l'offre
    assert draft.highlights.jobs and set(draft.highlights.jobs) <= {j.id for j in CV.career}
    assert "santé" in OFFER_DESCRIPTION
    ia = next(line for line in draft.skills if line.group == "IA")
    assert (
        ia.items[0] == "retrieval augmented generation"
    )  # les compétences de l'offre d'abord, rien n'est retiré
    assert sorted(ia.items) == sorted(next(g for g in CV.skills_groups if g.name == "IA").items)


def test_selection_is_the_base_of_the_draft() -> None:
    selection = Selection("key_first", ("ach.alpha-rag",), ("ach.exemple-team",))
    relevance = {a.id: Relevance(1.0, n + 1, a.id) for n, a in enumerate(CV.achievements)}
    draft = base_draft(CV, offer(), "en", selection, relevance, key_max=3)
    assert draft.layout == "key_first" and draft.language == "en"
    assert [c.source for c in draft.key_achievements] == ["ach.alpha-rag"]
    assert [c.source for c in draft.achievements] == ["ach.exemple-team"]


# --- sac à dos exact -----------------------------------------------------------------------------


def test_knapsack_is_exact_where_a_greedy_choice_is_wrong() -> None:
    # Capacité 10 : le glouton par valeur prend (6, valeur 9) puis rien ; l'optimum prend 5 + 5.
    assert knapsack([6, 5, 5], [9, 6, 6], 10) == [1, 2]
    assert knapsack([4], [1], 3) == []  # rien ne tient
    assert knapsack([], [], 5) == []


def test_knapsack_breaks_ties_towards_the_most_recent_items() -> None:
    # Éléments rangés du plus récent au plus ancien : valeurs égales, un seul tient
    assert knapsack([5, 5, 5], [7, 7, 7], 5) == [0]
    assert knapsack([5, 5, 5], [7, 7, 7], 10) == [0, 1]


def test_page2_selection_maximises_the_total_relevance_not_the_order() -> None:
    long, short = TEXTS[6], TEXTS[3]
    cv = dated_cv(
        [("big", "2015-01", long)]
        + [(f"s{n}", f"20{16 + n}-01", short) for n in range(6)]
        + [(f"l{n}", f"20{10 + n}-01", long) for n in range(8)]
    )
    measures = measure(cv, "fr")
    scores = {"big": 1.0} | {f"s{n}": 0.5 for n in range(6)} | {f"l{n}": 0.1 for n in range(8)}
    order = sorted(scores, key=lambda i: -scores[i])
    relevance = {i: Relevance(scores[i], rank, i) for rank, i in enumerate(order, start=1)}
    selection = select_base(cv, measures, relevance, order="recent_first", key_max=1)
    shown = [*selection.key, *selection.others]
    total = sum(scores[i] for i in shown)
    assert measures.budget.fits([measures.heights[i] for i in shown], 2 if selection.key else 1)
    # aucune autre sélection du même budget ne fait mieux qu'ajouter tous les courts
    assert total >= 1.0 + 0.5 * 6 - 1e-9 or all(f"s{n}" in shown for n in range(6))


def test_equal_relevance_keeps_the_most_recent_achievements() -> None:
    rows = [(f"a{n}", f"20{10 + n}-01", TEXTS[6]) for n in range(20)]
    cv = dated_cv(rows)
    measures = measure(cv, "fr")
    relevance = {a.id: Relevance(0.5, rank, a.id) for rank, a in enumerate(cv.achievements, 1)}
    selection = select_base(cv, measures, relevance, order="recent_first", key_max=1)
    shown = {*selection.key, *selection.others}
    newest = sorted(shown, key=lambda i: cv.achievements[int(i[1:])].start, reverse=True)
    assert {"a19"} <= shown and len(shown) < 20
    assert set(newest) == {f"a{n}" for n in range(20 - len(shown), 20)}  # les plus récents


def test_pinned_achievements_are_always_selected() -> None:
    rows = [(f"a{n}", f"20{10 + n}-01", TEXTS[6]) for n in range(20)]
    cv = dated_cv(rows)
    pinned = cv.achievements[0].model_copy(update={"pin": True})
    cv = cv.model_copy(update={"achievements": [pinned, *cv.achievements[1:]]})
    measures = measure(cv, "fr")
    relevance = ranked([a.id for a in reversed(cv.achievements)])  # a0 : le moins pertinent
    selection = select_base(cv, measures, relevance, order="recent_first", key_max=1)
    assert "a0" in [*selection.key, *selection.others]


def test_bullets_by_relevance_rendered_in_source_order_and_titles_follow_relevance() -> None:
    rag = next(a for a in CV.achievements if a.id == "ach.alpha-rag")
    measures = measure(CV, "fr")
    ids = [a.id for a in CV.achievements]
    relevance = ranked(ids)
    bullet_ids = [b.id for b in rag.bullets]
    alt = rag.alt_titles[0].id
    relevance[rag.id] = Relevance(
        relevance[rag.id].score,
        relevance[rag.id].rank,
        alt,
        {rag.id: 0.1, alt: 0.9},
        {b: float(n) for n, b in enumerate(bullet_ids)},  # la dernière puce est la plus pertinente
    )
    selection = select_base(CV, measures, relevance, order="recent_first", key_max=3)
    assert selection.titles[rag.id] == alt
    kept = selection.bullets[rag.id]
    assert list(kept) == [b for b in bullet_ids if b in kept]  # ordre de la source
    assert bullet_ids[-1] in kept
    draft = base_draft(CV, offer(), "fr", selection, relevance, key_max=3)
    choice = next(c for c in [*draft.key_achievements, *draft.achievements] if c.source == rag.id)
    assert choice.title == alt and [b.source for b in choice.bullets] == list(kept)
    assert choice.summary is None and all(b.text is None for b in choice.bullets)
    assert draft.summary and check_layout(draft, CV) == []


def test_a_bullet_that_does_not_fit_is_skipped() -> None:
    rag = next(a for a in CV.achievements if a.id == "ach.alpha-rag")
    measures = measure(CV, "fr")
    relevance = ranked([a.id for a in CV.achievements])
    relevance[rag.id] = Relevance(1.0, 1, rag.id, {rag.id: 1.0}, {b.id: 1.0 for b in rag.bullets})
    selection = select_base(CV, measures, relevance, order="recent_first", key_max=3)
    shown = [*selection.key, *selection.others]
    heights = [
        measures.title_pt[selection.titles[i]]
        + measures.summary_pt[i]
        + sum(measures.bullet_pt[b] for b in selection.bullets[i])
        for i in shown
    ]
    assert measures.budget.fits(heights, 2 if selection.key else 1)

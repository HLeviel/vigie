from datetime import UTC, datetime

import pytest

from tests.cv.make_helpers import OFFER_DESCRIPTION, offer
from tests.cv.test_points_layout import TEXTS, cv_of
from tests.cv.verify_helpers import CV, OFFER
from tests.match.fakes import FakeEmbedder
from vigie.cv.draft_render import check_layout, render_draft
from vigie.cv.measure import measure
from vigie.cv.select import (
    Relevance,
    Selection,
    base_draft,
    chronological,
    relevance_scores,
    select_base,
)
from vigie.cv.source import CvSource, load_cv_text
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
    return {i: Relevance(100.0 - n, 50.0, None, n + 1) for n, i in enumerate(order)}


# --- pertinence ----------------------------------------------------------------------------------


def test_relevance_is_lexical_when_semantic_weight_is_zero(tmp_path: object) -> None:
    with Store.open(":memory:") as store:  # type: ignore[arg-type]
        scores = relevance_scores(
            CV,
            offer(),
            "fr",
            FakeEmbedder(),
            EmbeddingStore(store),
            WeightsConfig(semantic=0, lexical=1),
            now=NOW,
        )
    assert set(scores) == {a.id for a in CV.achievements}
    # alpha-rag : rag, python, aws, tous cités par l'offre ; exemple-team : aucune compétence citée
    assert scores["ach.alpha-rag"].lexical == 100.0 and scores["ach.alpha-rag"].score == 100.0
    assert scores["ach.exemple-team"].lexical == 0.0 and scores["ach.exemple-team"].score == 0.0
    assert scores["ach.alpha-rag"].rank < scores["ach.exemple-team"].rank
    assert sorted(s.rank for s in scores.values()) == list(range(1, len(scores) + 1))


def test_relevance_mixes_semantic_and_lexical_with_the_weights() -> None:
    with Store.open(":memory:") as store:  # type: ignore[arg-type]
        embeddings = EmbeddingStore(store)
        mixed = relevance_scores(
            CV, offer(), "fr", FakeEmbedder(), embeddings, WeightsConfig(), now=NOW
        )
    sample = mixed["ach.alpha-rag"]
    assert sample.lexical is not None
    assert sample.score == pytest.approx(
        round(0.7 * sample.semantic + 0.3 * sample.lexical, 2), abs=0.01
    )
    without_skills = CV.achievements[0].model_copy(update={"skills": []})
    cv = CV.model_copy(update={"achievements": [without_skills, *CV.achievements[1:]]})
    with Store.open(":memory:") as store:  # type: ignore[arg-type]
        alone = relevance_scores(
            cv, offer(), "fr", FakeEmbedder(), EmbeddingStore(store), WeightsConfig(), now=NOW
        )["ach.alpha-rag"]
    assert alone.lexical is None and alone.score == alone.semantic  # le sémantique porte tout


def test_relevance_uses_the_embedding_cache_and_the_right_kinds() -> None:
    embedder = FakeEmbedder()
    with Store.open(":memory:") as store:  # type: ignore[arg-type]
        embeddings = EmbeddingStore(store)
        relevance_scores(CV, offer(), "fr", embedder, embeddings, WeightsConfig(), now=NOW)
        kinds = [kind for _, kind in embedder.calls]
        assert kinds == ["document", "query"] and embedder.texts_embedded == 1 + 17
        again = relevance_scores(CV, offer(), "fr", embedder, embeddings, WeightsConfig(), now=NOW)
        assert embedder.texts_embedded == 18  # tout vient du cache
        assert len(again) == 17


def test_english_offers_use_the_english_text_of_the_achievement() -> None:
    embedder = FakeEmbedder()
    with Store.open(":memory:") as store:  # type: ignore[arg-type]
        relevance_scores(
            CV, offer(), "en", embedder, EmbeddingStore(store), WeightsConfig(), now=NOW
        )
    sent = embedder.calls[1][0]
    assert any("Built a RAG engine" in text for text in sent)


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
    assert selection == Selection("key_first", ("old",), ())


# --- brouillon de base ---------------------------------------------------------------------------


def test_base_draft_is_clean_for_the_verifier_and_fits_two_pages() -> None:
    measures = measure(CV, "fr")
    from tests.cv.make_helpers import offer as make

    with Store.open(":memory:") as store:  # type: ignore[arg-type]
        relevance = relevance_scores(
            CV, make(), "fr", FakeEmbedder(), EmbeddingStore(store), WeightsConfig(), now=NOW
        )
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
    relevance = {a.id: Relevance(1.0, 1.0, None, n + 1) for n, a in enumerate(CV.achievements)}
    draft = base_draft(CV, offer(), "en", selection, relevance, key_max=3)
    assert draft.layout == "key_first" and draft.language == "en"
    assert [c.source for c in draft.key_achievements] == ["ach.alpha-rag"]
    assert [c.source for c in draft.achievements] == ["ach.exemple-team"]


def test_embedding_text_includes_every_title_of_the_achievement() -> None:
    from vigie.cv.select import _embedding_text

    rag = next(a for a in CV.achievements if a.id == "ach.alpha-rag")
    fr = _embedding_text(rag, "fr")
    assert fr.startswith(
        "Moteur de recherche documentaire RAG . Assistant IA pour la documentation"
    )
    assert "Recherche sémantique sur 40 000 documents" in fr and rag.summary in fr
    en = _embedding_text(rag, "en")
    assert en.startswith("RAG document search engine . AI assistant for technical documentation")
    # sans intitulé supplémentaire : texte de l'ancien format, donc embedding inchangé
    gamma = next(a for a in CV.achievements if not a.alt_titles and not a.title_en)
    assert _embedding_text(gamma, "fr").startswith(f"{gamma.title} . {gamma.summary}")

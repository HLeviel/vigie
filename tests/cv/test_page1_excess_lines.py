"""`lignes_en_trop.page1` : un nombre de lignes, mesuré par le gabarit (spec cv 9)."""

from typing import Any

import pytest

from tests.cv.test_page1_templates import RAG, line
from tests.cv.verify_helpers import CV, draft
from vigie.cv import draft_render
from vigie.cv.draft_render import layout_feedback
from vigie.cv.measure import LinesCache
from vigie.cv.render import all_views, build_inputs, query_marks
from vigie.cv.writer import Verification, verification_result


def excess(count: int) -> int:
    lines = [line("Moteur RAG " + "rapide " * 24 + "fin", RAG) for _ in range(count)]
    return layout_feedback(draft(experience=lines), CV, cache=LinesCache(None)).page1_excess_lines


def test_a_page_one_that_fits_has_no_excess() -> None:
    assert excess(1) == 0


def test_excess_is_a_line_count_that_grows_with_the_overflow() -> None:
    small, large = excess(20), excess(40)
    assert 1 <= small < large
    # chaque ligne générée en occupe au moins deux : 28 lignes de plus en excès, au moins 28 lignes
    assert large - small >= 28


def test_the_template_reports_the_overflow_in_points() -> None:
    marks = query_marks(build_inputs(CV, "fr", "page1", all_views(CV, "fr")))
    end = next(m for m in marks if m["kind"] == "page1-end")
    assert end["page"] == 1 and end["overflow-pt"] == 0


def test_a_template_without_overflow_pt_gives_at_least_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = draft_render.query_marks

    def stripped(inputs: dict[str, str]) -> list[dict[str, Any]]:
        return [{k: v for k, v in m.items() if k != "overflow-pt"} for m in real(inputs)]

    monkeypatch.setattr(draft_render, "query_marks", stripped)
    assert excess(40) == 1


def test_the_tool_answer_carries_the_line_count() -> None:
    lines = [line("Moteur RAG " + "rapide " * 24 + "fin", RAG) for _ in range(40)]
    layout = layout_feedback(draft(experience=lines), CV, cache=LinesCache(None))
    answer = verification_result(Verification([], layout))
    assert answer["lignes_en_trop"]["page1"] == layout.page1_excess_lines > 1

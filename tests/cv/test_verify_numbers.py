from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.cv.verify_helpers import CV, check, draft, found, with_text
from vigie.cv.schema import Draft
from vigie.cv.verify.checks import Facts, _Verifier
from vigie.cv.verify.numbers import all_months, all_values, duration_tokens, number_tokens

D = Decimal


@pytest.mark.parametrize(
    "text, expected",
    [
        ("40 000 documents", {D(40000)}),
        ("40 000 documents", {D(40000)}),  # espace insécable
        ("40 000 documents", {D(40000)}),  # espace fine insécable
        ("40000 documents", {D(40000)}),
        ("40k documents", {D(40000)}),
        ("40K documents", {D(40000)}),
        ("2M d'utilisateurs", {D(2_000_000)}),
        ("1,5 point", {D("1.5")}),
        ("1.5 point", {D("1.5")}),
        ("1 234 567,89 euros", {D("1234567.89")}),
        ("1.234.567 euros", {D(1234567)}),
        ("1,234.56 dollars", {D("1234.56")}),
        ("1,500 fois", {D("1.5"), D(1500)}),  # ambigu : les deux lectures
        ("0,500 seconde", {D("0.5")}),
        ("30 % de gain", {D(30)}),
        ("30% de gain", {D(30)}),
        ("x3 plus vite", {D(3)}),
        ("3x plus vite", {D(3)}),
        ("divisé par 3", {D(3)}),
        ("temps divisé par trois", {D(3)}),
        ("30 pour cent", {D(30)}),  # « cent » n'est pas lu comme 100
        ("deux cents clients", {D(2), D(100)}),
    ],
)
def test_number_values(text: str, expected: set[Decimal]) -> None:
    assert set(all_values(text)) == expected


def test_adjacent_numbers_are_not_merged() -> None:
    assert set(all_values("de 2021 100 clients")) == {D(2021), D(100)}
    assert set(all_values("12 345 678")) == {D(12345678)}
    assert set(all_values("40 0000")) == {D(40), D(0)}


def test_years_are_flagged_and_other_four_digit_numbers_are_not() -> None:
    kinds = {t.raw: t.year for t in number_tokens("en 2024, 5000 documents et 1800")}
    assert kinds == {"2024": True, "5000": False, "1800": False}


def test_durations_are_normalized_to_months() -> None:
    assert all_months("10 ans d'expérience") == {D(120)}
    assert all_months("1 an et 6 mois") == {D(12), D(6)}
    assert all_months("12 mois") == all_months("1 an")
    assert all_months("10+ ans, 3-year plan, dix ans") == {D(120), D(36)}
    assert all_months("1,5 an") == {D(18)}
    assert [d.raw for d in duration_tokens("5 ans")] == ["5 ans"]
    assert all_months("anglais courant, 3 anglais") == set()  # « an » n'est pas un préfixe


def test_numbers_inside_durations_are_left_to_the_dates_control() -> None:
    assert [t.raw for t in number_tokens("10 ans et 40 clients")] == ["40"]


@pytest.mark.parametrize(
    "text, control, element",
    [
        ("Moteur RAG sur 400 000 documents.", "Chiffres", "400 000"),  # ordre de grandeur
        ("Moteur RAG sur 4 000 documents.", "Chiffres", "4 000"),
        ("Moteur RAG, temps de réponse divisé par 5.", "Chiffres", "5"),
        ("Moteur RAG, 99 % de précision.", "Chiffres", "99"),
        ("Moteur RAG chez 3 clients, en 2019.", "Dates", "2019"),
        ("Moteur RAG avec 10 ans d'expérience.", "Dates", "10 ans"),
        ("Moteur RAG avec dix ans d'expérience.", "Dates", "dix ans"),
        ("Moteur RAG depuis 6 mois.", "Dates", "6 mois"),
        ("Moteur RAG pour douze clients.", "Chiffres", "douze"),
    ],
)
def test_invented_numbers_are_rejected(text: str, control: str, element: str) -> None:
    assert (control, element) in found(check(with_text("ach.alpha-rag", text)))


@pytest.mark.parametrize(
    "text",
    [
        "Moteur RAG sur 40000 documents, temps divisé par 3.",
        "Moteur RAG sur 40 000 documents, réponse x3 plus rapide.",
        "Moteur RAG sur 40k documents, réponses trois fois plus rapides.",
        "RAG engine over 40,000 documents, 3x faster.",
        "Moteur RAG livré en 2024 pour Alpha Industrie.",  # année de la source
    ],
)
def test_equivalent_forms_of_source_numbers_are_accepted(text: str) -> None:
    assert check(with_text("ach.alpha-rag", text)) == []


def test_duration_from_the_source_is_accepted_in_months_or_years() -> None:
    source = "ach.exemple-team"
    assert check(with_text(source, "Direction technique, 4 développeurs.")) == []
    # sum.1 : « 15 ans d'expérience »
    ok = {"text": "Plus de 15 ans d'expérience.", "sources": ["sum.1"]}
    assert check(_summary(ok)) == []
    assert check(_summary({"text": "180 mois d'expérience.", "sources": ["sum.1"]})) == []
    bad = check(_summary({"text": "20 ans d'expérience.", "sources": ["sum.1"]}))
    assert ("Dates", "20 ans") in found(bad)


def _summary(line: dict[str, object]) -> Draft:
    return draft(summary=[line])


SOURCE_TEXT = "Moteur sur 12 clients, 40 000 documents, 1,5 point, 30 % de gain, en 2021"


@given(st.integers(min_value=0, max_value=10_000_000))
def test_a_number_absent_from_the_sources_is_always_rejected(n: int) -> None:
    from tests.cv.verify_helpers import draft

    verifier = _Verifier(draft(), CV, None, 3, 250, [], 4)
    facts = Facts(SOURCE_TEXT)
    verifier.check_text("p", f"Amélioration de {n} unités", facts)
    present = n in {12, 40000, 30, 2021}  # 1,5 ne rend pas le nombre 1 « présent »
    rejected = {(r.control, r.element) for r in verifier.rejections}
    if present:
        assert rejected == set()
    else:
        assert any(control in {"Chiffres", "Dates"} for control, _ in rejected)


@given(st.integers(min_value=1000, max_value=9_999_999).filter(lambda n: "1970" not in str(n)))
def test_any_formatting_of_a_source_number_is_accepted(n: int) -> None:
    # 1970 est exclu : c'est la valeur conventionnelle « non renseignée », jamais acceptée.
    from tests.cv.verify_helpers import draft

    grouped = f"{n:,}".replace(",", " ")
    variants = [str(n), grouped, grouped.replace(" ", " "), grouped.replace(" ", " ")]
    verifier = _Verifier(draft(), CV, None, 3, 250, [], 4)
    for source in variants:
        for candidate in variants:
            verifier.check_text("p", f"Gain de {candidate}", Facts(f"Gain de {source}"))
    # une année plausible est lue comme telle, mais reste acceptée si la source la contient
    assert verifier.rejections == []

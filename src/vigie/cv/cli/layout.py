"""Mesure et CV complet : ``vigie cv lines`` et ``full``."""

import csv
import io
from pathlib import Path
from typing import Annotated

import typer

from vigie.career.source import (
    UNKNOWN_MONTH,
)
from vigie.cv.cli.common import (
    DEFAULT_OUTPUT,
    ConfigOption,
    LangOption,
    app,
    fail,
    load_source,
    measure_source,
    target_languages,
)
from vigie.cv.render import (
    RenderError,
    full_cv_pdf,
    page1_fits,
    period,
)
from vigie.files import write_private


@app.command()
def lines(config: ConfigOption = None, lang: LangOption = None) -> None:
    """Lignes mesurées par accomplissement et budget de la page 2 (privé : données du CV)."""
    source, cv_language = load_source(config)
    language = target_languages(cv_language, lang)[0]
    result = measure_source(source, language)
    budget = result.budget
    typer.echo(
        f"page 2 : {budget.lines} lignes disponibles ({budget.available_pt:.1f} pt, "
        f"activités déduites : {budget.reserved_pt:.1f} pt), titre de section : "
        f"{budget.section_cost} ligne(s), espacement entre blocs : {budget.gap_pt:.1f} pt, "
        f"hauteur d'une ligne : {budget.line_pt:.2f} pt"
    )
    typer.echo("id | emploi | dates | lignes")
    jobs = {job.id: job for job in source.career}
    for item in source.achievements:
        dates = period(item.start, item.end, language)
        typer.echo(f"{item.id} | {jobs[item.job].id} | {dates} | {result.lines[item.id]}")
    typer.echo(
        f"total : {sum(result.lines.values())} ligne(s) pour {len(result.lines)} "
        f"accomplissement(s) (mesurés : {result.measured}, en cache : {result.cached})"
    )


@app.command()
def full(
    config: ConfigOption = None,
    lang: LangOption = None,
    output: Annotated[Path, typer.Option("--output", help="Dossier de sortie.")] = DEFAULT_OUTPUT,
) -> None:
    """CV complet (tous les accomplissements, autant de pages que nécessaire) et CSV des lignes."""
    source, cv_language = load_source(config)
    language = target_languages(cv_language, lang)[0]
    try:
        if not page1_fits(source, language):
            raise fail("page 1 : déborde sur une deuxième page (voir `vigie cv check`)")
        pdf = full_cv_pdf(source, language)
    except RenderError as exc:
        raise fail(str(exc)) from None
    result = measure_source(source, language)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["id", "job", "start", "end", "lines", "lang"])
    for item in source.achievements:
        writer.writerow(
            [
                item.id,
                item.job,
                "" if item.start == UNKNOWN_MONTH else item.start,
                item.end or "",
                result.lines[item.id],
                language,
            ]
        )
    try:
        write_private(output / f"cv-complet-{language}.pdf", pdf)
        write_private(output / f"lignes-{language}.csv", buffer.getvalue().encode("utf-8"))
    except OSError as exc:
        raise fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(
        f"CV complet écrit : {len(source.achievements)} accomplissement(s), "
        f"{sum(result.lines.values())} ligne(s) mesurées, tableau des lignes en CSV"
    )

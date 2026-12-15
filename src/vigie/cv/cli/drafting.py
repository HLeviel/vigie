"""Rédaction et rendu : ``vigie cv verify``, ``render``, ``context``, ``draft`` et ``make``."""

import json
import re
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from vigie.career.source import (
    CvSource,
    CvSourceError,
    load_cv_file,
)
from vigie.cv.cli.common import (
    DEFAULT_OUTPUT,
    ConfigOption,
    DbOption,
    LetterOption,
    app,
    apply_theme,
    cost_text,
    cv_setup,
    fail,
    prepare_offer,
    profile_skills,
    warn_llm_check,
)
from vigie.cv.config import CvConfig
from vigie.cv.conversation import WriterError
from vigie.cv.draft_render import (
    RenderedDraft,
    check_layout,
    layout_feedback,
    output_stem,
    render_draft,
    report_json,
)
from vigie.cv.fail_closed import LAYOUT_CONTROL
from vigie.cv.letter import letter_markdown, letter_pdf, letter_stem
from vigie.cv.measure import DEFAULT_CACHE_PATH, LinesCache
from vigie.cv.pipeline import Prepared
from vigie.cv.relevance import RelevanceStats
from vigie.cv.render import (
    Language,
    RenderError,
)
from vigie.cv.schema import (
    Draft,
    DraftError,
    LetterParagraph,
    ensure_matches_cv,
    load_draft_file,
)
from vigie.cv.store import CvRun, CvRunStore
from vigie.cv.verify import OfferInfo, Rejection, verify_draft
from vigie.cv.writer import (
    LETTER_PROMPT_VERSION,
    PROMPT_VERSION,
    LetterResult,
    Verification,
    WriterResult,
    write_draft,
    write_letter,
)
from vigie.exit_codes import EXIT_REJECTIONS, EXIT_TYPST
from vigie.files import write_private
from vigie.llm.openrouter import OpenRouterClient, Usage
from vigie.match.profile import ProfileError, load_match_profile
from vigie.radar.config import ConfigError, RadarConfig, resolve_config
from vigie.radar.database import open_database
from vigie.settings import Settings


def _load_draft(
    config: Path | None, brouillon: Path
) -> tuple[RadarConfig, CvConfig, CvSource, Draft]:
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise fail(str(exc)) from None
    cv_cfg = resolved.cv
    if cv_cfg is None:
        raise fail("section cv absente de la configuration")
    apply_theme(cv_cfg, config)
    try:
        source = load_cv_file(cv_cfg.source)
        draft = load_draft_file(brouillon)
        ensure_matches_cv(draft, source.cv_hash)
    except (CvSourceError, DraftError) as exc:
        raise fail(str(exc)) from None
    return resolved, cv_cfg, source, draft


def _offer_info(db: Path | None, draft: Draft, *, needed: bool) -> OfferInfo | None:
    """Noms propres de l'offre du brouillon ; la base n'est lue que si ``needed``."""
    if not needed:
        return None
    with open_database(db, write=False) as store:
        found = store.offers_by_uid([draft.offer_uid])
    if not found:
        raise fail("offre du brouillon introuvable dans la base")
    item = found[0]
    return OfferInfo(item.title, item.company, item.location_label)


def _verify(
    resolved: RadarConfig,
    cv_cfg: CvConfig,
    source: CvSource,
    draft: Draft,
    offer: OfferInfo | None,
) -> list[Rejection]:
    extra: list[str] = []
    if resolved.match is not None:
        try:
            extra = profile_skills(load_match_profile(resolved.match))
        except ProfileError:
            typer.echo("profil non lu : vocabulaire de compétences réduit au CV et aux synonymes")
    return verify_draft(
        draft,
        source,
        offer=offer,
        key_max=cv_cfg.key_max,
        letter_max_words=cv_cfg.letter.max_words,
        extra_skills=extra,
        experience_max=cv_cfg.experience_max,
    )


@app.command()
def verify(
    brouillon: Annotated[Path, typer.Argument(help="Brouillon JSON à vérifier.")],
    config: ConfigOption = None,
    db: DbOption = None,
    no_layout: Annotated[
        bool,
        typer.Option(
            "--no-layout", help="Sans contrôle de mise en page (tests des autres contrôles)."
        ),
    ] = False,
) -> None:
    """Vérifie un brouillon (garde-fou) : code 6 si au moins un rejet, 1 si invalide, 7 si la
    composition Typst échoue.

    Le contrôle « Mise en page » compose le CV en mémoire (aucun fichier écrit). La base n'est lue
    que si le brouillon contient une lettre (noms propres de l'offre).
    """
    resolved, cv_cfg, source, draft = _load_draft(config, brouillon)
    offer = _offer_info(db, draft, needed=bool(draft.letter))
    rejections = _verify(resolved, cv_cfg, source, draft, offer)
    if not no_layout:
        try:
            rejections += check_layout(draft, source, order=cv_cfg.order, key_max=cv_cfg.key_max)
        except RenderError as exc:
            raise fail(str(exc), EXIT_TYPST) from None
    typer.echo(f"brouillon lu : {len(rejections)} rejet(s)")
    # Chemin, contrôle et élément en cause (un chiffre, une compétence, un identifiant) :
    # jamais la phrase. À lire en local ou dans vigie-run, comme `context` et `make`.
    for rejection in rejections:
        typer.echo(f"  {rejection.path} | {rejection.control} | {rejection.element}")
    if rejections:
        raise typer.Exit(EXIT_REJECTIONS)


@app.command()
def render(
    brouillon: Annotated[Path, typer.Argument(help="Brouillon JSON à rendre.")],
    config: ConfigOption = None,
    db: DbOption = None,
    output: Annotated[Path, typer.Option("--output", help="Dossier de sortie.")] = DEFAULT_OUTPUT,
) -> None:
    """CV de deux pages (PDF et Markdown), échec fermé : sort toujours un CV vérifié.

    Code 0 : aucune substitution. Code 6 : CV produit, mais un élément rejeté a été remplacé par le
    texte source ou retiré (voir `rapport.json`). Code 1 : brouillon invalide, code 7 : composition
    Typst impossible (aucun fichier dans ces deux cas). La base n'est lue que s'il y a une lettre
    ou si `--db` est donné (nom de l'entreprise dans le nom des fichiers).
    """
    resolved, cv_cfg, source, draft = _load_draft(config, brouillon)
    offer = _offer_info(db, draft, needed=bool(draft.letter) or db is not None)
    rejections = _verify(resolved, cv_cfg, source, draft, offer)
    try:
        rendered = render_draft(
            draft,
            source,
            rejections,
            order=cv_cfg.order,
            key_max=cv_cfg.key_max,
            letter_max_words=cv_cfg.letter.max_words,
            cache=LinesCache(DEFAULT_CACHE_PATH),
        )
    except RenderError as exc:
        raise fail(str(exc), EXIT_TYPST) from None
    stem = output_stem((offer and offer.company) or draft.offer_uid, date.today())
    _write_outputs(output, stem, rendered, brouillon.read_bytes())
    report = rendered.report
    typer.echo(
        f"CV rendu : 2 pages, {len(report['achievements'])} accomplissement(s) "
        f"({report['layout']}), {report['page2']['free_lines']} ligne(s) libres en page 2, "
        f"{len(rendered.rejections)} rejet(s) ou retrait(s), 4 fichier(s) écrits"
    )
    if rendered.rejections:
        raise typer.Exit(EXIT_REJECTIONS)


def _write_outputs(output: Path, stem: str, rendered: RenderedDraft, draft_json: bytes) -> None:
    try:
        write_private(output / f"{stem}.pdf", rendered.pdf)
        write_private(output / f"{stem}.md", rendered.markdown.encode("utf-8"))
        write_private(output / "brouillon.json", draft_json)
        write_private(output / "rapport.json", report_json(rendered.report).encode("utf-8"))
    except OSError as exc:
        raise fail(f"Écriture impossible : {exc.strerror}") from None


@app.command()
def context(
    uid: Annotated[str, typer.Argument(help="`uid` de l'offre (voir le digest).")],
    config: ConfigOption = None,
    db: DbOption = None,
    output: Annotated[
        Path | None, typer.Option("--output", help="Fichier JSON (mode 0600) ; défaut : sortie.")
    ] = None,
) -> None:
    """Contexte de rédaction d'une offre (privé : contient l'offre et le parcours).

    Préférer `--output` : sans lui, le JSON est écrit sur la sortie standard.
    """
    _check_uid(uid)
    _, cv_cfg, match_cfg, source = cv_setup(config)
    with open_database(db, write=False) as store:
        prepared = prepare_offer(uid, cv_cfg, match_cfg, source, store)
    text = json.dumps(prepared.context, ensure_ascii=False, indent=2) + "\n"
    if output is None:
        typer.echo(text, nl=False)
        return
    try:
        write_private(output, text.encode("utf-8"))
    except OSError as exc:
        raise fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(
        f"contexte écrit : {len(prepared.context['achievements'])} accomplissement(s), "
        f"langue {prepared.language}, sélection de base "
        f"{len(prepared.selection.key) + len(prepared.selection.others)} accomplissement(s)"
    )


@app.command()
def draft(
    uid: Annotated[str, typer.Argument(help="`uid` de l'offre (voir le digest).")],
    config: ConfigOption = None,
    db: DbOption = None,
    letter: LetterOption = None,
    output: Annotated[
        Path | None, typer.Option("--output", help="Fichier JSON (défaut : sortie standard).")
    ] = None,
) -> None:
    """Brouillon rédigé par le LLM et corrigé, sans rendu (privé : texte du brouillon).

    Le LLM vérifie son brouillon au plus `cv.llm.max_tool_calls` fois (boucle d'outil) ; les
    rejets restants sont comptés (code 6) mais le fichier est écrit : `render` les remplacera ou
    retirera.
    """
    _check_uid(uid)
    resolved, cv_cfg, match_cfg, source = cv_setup(config)
    if not cv_cfg.llm.enabled:
        raise fail("rédaction LLM désactivée (cv.llm.enabled) ; utiliser `make --no-llm`")
    with open_database(db, write=False) as store:
        prepared = prepare_offer(uid, cv_cfg, match_cfg, source, store)
        offer = prepared.offer
        info = OfferInfo(offer.title, offer.company, offer.location_label)
        written, written_letter = _write_all(
            resolved,
            cv_cfg,
            source,
            prepared,
            info,
            cv_cfg.letter.enabled if letter is None else letter,
        )
    final = written.draft
    if written_letter is not None:
        final = final.model_copy(update={"letter": written_letter.letter})
    text = final.model_dump_json(indent=2) + "\n"
    if output is None:
        typer.echo(text, nl=False)
    else:
        try:
            write_private(output, text.encode("utf-8"))
        except OSError as exc:
            raise fail(f"Écriture impossible : {exc.strerror}") from None
    remaining = len(written.rejections) + (len(written_letter.rejections) if written_letter else 0)
    first = written.first_rejections + (written_letter.first_rejections if written_letter else 0)
    usage = _total_usage(written, written_letter)
    typer.echo(
        f"brouillon rédigé{' avec lettre' if written_letter else ''} : {usage.calls} appel(s), "
        f"{written.verifications} vérification(s) ({OUTCOMES[written.outcome]}), {remaining} "
        f"rejet(s) restant(s) (premier jet : {first}), {usage.prompt_tokens} jeton(s) en entrée, "
        f"{usage.completion_tokens} en sortie{cost_text(usage)}",
        err=output is None,
    )
    if remaining:
        raise typer.Exit(EXIT_REJECTIONS)


# Forme d'un `uid` : `source:identifiant` (la source peut contenir « : »), sans espace ni caractère
# de contrôle, ne commençant pas par « - » (jamais lu comme une option).
UID_PATTERN = re.compile(r"(?![-])[^\s\x00-\x1f\x7f]+:[^\s\x00-\x1f\x7f]+")


UID_MAX_LENGTH = 300


def _check_uid(uid: str) -> None:
    """Refuse un `uid` mal formé, sans jamais afficher sa valeur."""
    if len(uid) > UID_MAX_LENGTH or UID_PATTERN.fullmatch(uid) is None:
        raise fail("uid invalide : forme attendue source:identifiant (voir le digest)")


@app.command()
def make(
    uid: Annotated[str, typer.Argument(help="`uid` de l'offre (voir le digest).")],
    config: ConfigOption = None,
    db: DbOption = None,
    no_llm: Annotated[
        bool, typer.Option("--no-llm", help="Sélection de base seule, textes sources.")
    ] = False,
    letter: LetterOption = None,
    output: Annotated[Path, typer.Option("--output", help="Dossier de sortie.")] = DEFAULT_OUTPUT,
) -> None:
    """Contexte, brouillon, vérification et rendu d'un CV (et d'une lettre) pour une offre.

    Sans LLM, le CV est la sélection de base (textes sources à l'identique) et `contexte.json`
    donne le contexte complet que le LLM recevrait (tous les accomplissements). Mêmes codes de
    sortie que `render` : 0, 6 (substitution ou retrait), 1, 7. La lettre exige le LLM : sans lui,
    `--letter` est refusé. Une ligne est ajoutée à `cv_runs`
    (compteurs seulement) ; avec un état S3, elle n'est pas renvoyée (lecture seule, spec 13).
    """
    _check_uid(uid)
    resolved, cv_cfg, match_cfg, source = cv_setup(config)
    warn_llm_check(cv_cfg)
    use_llm = cv_cfg.llm.enabled and not no_llm
    if letter and not use_llm:
        raise fail("lettre : exige la rédaction par LLM (cv.llm.enabled, sans --no-llm)")
    want_letter = use_llm and (cv_cfg.letter.enabled if letter is None else letter)
    with open_database(db, write=False) as store:
        prepared = prepare_offer(uid, cv_cfg, match_cfg, source, store)
        offer, draft = prepared.offer, prepared.draft
        info = OfferInfo(offer.title, offer.company, offer.location_label)
        written: WriterResult | None = None
        written_letter: LetterResult | None = None
        if use_llm:
            written, written_letter = _write_all(
                resolved, cv_cfg, source, prepared, info, want_letter
            )
            draft = written.draft
            if written_letter is not None:
                draft = draft.model_copy(update={"letter": written_letter.letter})
        content = _verify(resolved, cv_cfg, source, draft, info)
        try:
            first = (
                written.first_rejections
                + (written_letter.first_rejections if written_letter else 0)
                if written is not None
                else len(content)
                + len(check_layout(draft, source, order=cv_cfg.order, key_max=cv_cfg.key_max))
            )
            rendered = render_draft(
                draft,
                source,
                content,
                order=cv_cfg.order,
                key_max=cv_cfg.key_max,
                letter_max_words=cv_cfg.letter.max_words,
                cache=LinesCache(DEFAULT_CACHE_PATH),
                relevance={i: r.score for i, r in prepared.relevance.items()},
                llm=_llm_report(cv_cfg, written, written_letter),
                relevance_report=relevance_report(prepared.relevance_stats),
                offer_description=prepared.description_kind,
            )
        except RenderError as exc:
            raise fail(str(exc), EXIT_TYPST) from None
        today = date.today()
        stem = output_stem(offer.company or offer.uid, today)
        _write_outputs(output, stem, rendered, draft.model_dump_json(indent=2).encode("utf-8"))
        files = 4
        if written is None:  # sans LLM : exactement ce que le LLM recevrait (CV non tronqué)
            context_text = json.dumps(prepared.context, ensure_ascii=False, indent=2) + "\n"
            try:
                write_private(output / "contexte.json", context_text.encode("utf-8"))
            except OSError as exc:
                raise fail(f"Écriture impossible : {exc.strerror}") from None
            files += 1
        if rendered.letter:  # une lettre sans aucun paragraphe vérifié n'est pas produite
            files += _write_letter_files(
                output, offer.company or offer.uid, source, prepared.language, rendered, info, today
            )
        report = rendered.report
        trimmed = sum(
            1 for r in rendered.rejections if r.control == LAYOUT_CONTROL and r.path != "page1"
        )
        CvRunStore(store).add(
            CvRun(
                uid=offer.uid,
                cv_hash=source.cv_hash,
                mode="cli" if written is not None else "no-llm",
                model=(cv_cfg.llm.model or "") if written is not None else "",
                prompt_version=_prompt_versions(
                    written_letter, written is not None, prepared.relevance_stats
                ),
                layout=report["layout"],
                achievements=len(report["achievements"]),
                lines_free=report["page2"]["free_lines"],
                trimmed=trimmed,
                rejections_first=first,
                rejections_final=len(rendered.rejections),
                tokens_in=_total_usage(written, written_letter).prompt_tokens if written else 0,
                tokens_out=_total_usage(written, written_letter).completion_tokens
                if written
                else 0,
                relevance_provider=prepared.relevance_stats.provider,
                relevance_model=prepared.relevance_stats.model,
                relevance_calls=prepared.relevance_stats.calls,
                relevance_tokens=prepared.relevance_stats.input_tokens,
                relevance_cost=prepared.relevance_stats.cost,
                relevance_unanswered=prepared.relevance_stats.unanswered,
                offer_description=prepared.description_kind,
            )
        )
    typer.echo(
        f"CV produit {'par LLM' if written else 'sans LLM'} : 2 pages, "
        f"{len(report['achievements'])} accomplissement(s) "
        f"({report['layout']}), langue {prepared.language}, {report['page2']['free_lines']} "
        f"ligne(s) libres en page 2, {len(rendered.rejections)} rejet(s) ou retrait(s), "
        f"{files} fichier(s) écrits"
    )
    stats = prepared.relevance_stats
    if stats.provider == "jev":
        typer.echo(
            f"pertinence : Jev {stats.model}, {stats.calls} appel(s), {stats.asked} question(s), "
            f"{stats.cached} en cache, {stats.unanswered} sans réponse, "
            f"{stats.input_tokens} jeton(s) en entrée"
            + (f", coût {stats.cost:.4f} crédit(s)" if stats.cost is not None else "")
        )
    if written is not None:
        usage = _total_usage(written, written_letter)
        typer.echo(
            f"LLM : {usage.calls} appel(s), {written.verifications} vérification(s) "
            f"({OUTCOMES[written.outcome]}), {usage.prompt_tokens} jeton(s) en entrée, "
            f"{usage.completion_tokens} en sortie{cost_text(usage)} ; lettre : "
            f"{report['letter']['kept']} paragraphe(s) conservé(s) sur {len(draft.letter)}"
        )
    if rendered.rejections:
        raise typer.Exit(EXIT_REJECTIONS)


OUTCOMES = {
    "submitted": "brouillon soumis",
    "best": "meilleur brouillon vérifié retenu",
    "base": "repli sur la sélection sans LLM",
}


def _total_usage(written: WriterResult, written_letter: LetterResult | None) -> Usage:
    usage = Usage()
    for part in (written.usage, written_letter.usage if written_letter else Usage()):
        usage.calls += part.calls
        usage.prompt_tokens += part.prompt_tokens
        usage.completion_tokens += part.completion_tokens
        if part.cost is not None:
            usage.cost = (usage.cost or 0.0) + part.cost
    return usage


def _prompt_versions(
    written_letter: LetterResult | None, with_llm: bool, relevance: RelevanceStats
) -> str:
    """Versions des prompts utilisés : rédaction, lettre, questions de pertinence (Jev)."""
    parts = [PROMPT_VERSION] if with_llm else []
    if with_llm and written_letter:
        parts.append(LETTER_PROMPT_VERSION)
    if relevance.provider == "jev":
        parts.append(relevance.questions_version)
    return "+".join(parts)


def relevance_report(stats: RelevanceStats) -> dict[str, object]:
    """Pertinence dans le rapport : compteurs seulement (la version datée du modèle y figure)."""
    return {
        "provider": stats.provider,
        "model": stats.model,
        "question": stats.question,
        "calls": stats.calls,
        "tokens_in": stats.input_tokens,
        "cost": stats.cost,
        "asked": stats.asked,
        "cached": stats.cached,
        "unanswered": stats.unanswered,
    }


def _llm_report(
    cv_cfg: CvConfig, written: WriterResult | None, written_letter: LetterResult | None
) -> dict[str, object] | None:
    if written is None:
        return None
    usage = _total_usage(written, written_letter)
    return {
        "model": cv_cfg.llm.model or "",
        "prompt_version": _prompt_versions(written_letter, True, RelevanceStats()),
        "calls": usage.calls,
        "tokens_in": usage.prompt_tokens,
        "tokens_out": usage.completion_tokens,
        "verifications": written.verifications,
        "outcome": written.outcome,
        "cost": round(usage.cost, 6) if usage.cost is not None else None,
    }


def _write_letter_files(
    output: Path,
    company: str,
    source: CvSource,
    language: Language,
    rendered: RenderedDraft,
    info: OfferInfo,
    today: date,
) -> int:
    try:
        pdf = letter_pdf(source, language, rendered.letter, info, today)
    except RenderError as exc:
        raise fail(str(exc), EXIT_TYPST) from None
    stem = letter_stem(company, today)
    markdown = letter_markdown(source, language, rendered.letter, info, today)
    try:
        write_private(output / f"{stem}.pdf", pdf)
        write_private(output / f"{stem}.md", markdown.encode("utf-8"))
    except OSError as exc:
        raise fail(f"Écriture impossible : {exc.strerror}") from None
    return 2


def _write(
    resolved: RadarConfig,
    cv_cfg: CvConfig,
    source: CvSource,
    prepared: Prepared,
    info: OfferInfo,
) -> WriterResult:
    """Appelle le LLM (clé exigée) ; échec fermé : aucune sortie, message sans texte du serveur."""
    settings = Settings()
    missing = settings.missing(["cv_llm"])
    if missing:
        raise fail("rédaction LLM : variables manquantes : " + ", ".join(missing))
    llm = cv_cfg.llm
    if settings.openrouter_api_key is None or llm.model is None:  # pragma: no cover - `missing`
        raise fail("rédaction LLM : clé ou modèle manquant")  # et la config l'excluent déjà
    cache = LinesCache(DEFAULT_CACHE_PATH)

    def verify(candidate: Draft) -> Verification:
        found = _verify(resolved, cv_cfg, source, candidate, info)
        layout = layout_feedback(
            candidate, source, order=cv_cfg.order, key_max=cv_cfg.key_max, cache=cache
        )
        if layout.page1_excess_lines:
            found.append(Rejection("page1", LAYOUT_CONTROL, "déborde"))
        return Verification(found, layout)

    try:
        return write_draft(
            prepared.context,
            prepared.draft,
            api=OpenRouterClient(settings.openrouter_api_key),
            model=llm.model,
            temperature=llm.temperature,
            max_tokens=llm.max_tokens,
            max_tool_calls=llm.max_tool_calls,
            max_total_tokens=llm.max_total_tokens,
            verify=verify,
        )
    except WriterError as exc:
        raise fail(f"{exc} ; utiliser --no-llm ou changer de modèle") from None
    except RenderError as exc:
        raise fail(str(exc), EXIT_TYPST) from None


def _write_all(
    resolved: RadarConfig,
    cv_cfg: CvConfig,
    source: CvSource,
    prepared: Prepared,
    info: OfferInfo,
    want_letter: bool,
) -> tuple[WriterResult, LetterResult | None]:
    written = _write(resolved, cv_cfg, source, prepared, info)
    if not want_letter:
        return written, None
    return written, _write_letter(resolved, cv_cfg, source, prepared, info, written.draft)


def _write_letter(
    resolved: RadarConfig,
    cv_cfg: CvConfig,
    source: CvSource,
    prepared: Prepared,
    info: OfferInfo,
    draft: Draft,
) -> LetterResult:
    """Seconde rédaction : la lettre, avec le même contexte (sans identité) et le choix du CV."""
    settings = Settings()
    llm = cv_cfg.llm
    api_key = settings.openrouter_api_key
    if api_key is None or llm.model is None:  # pragma: no cover - déjà contrôlé par `_write`
        raise fail("rédaction LLM : clé ou modèle manquant")
    context = {
        **prepared.context,
        "cv_selection": {
            "key": [choice.source for choice in draft.key_achievements],
            "others": [choice.source for choice in draft.achievements],
        },
    }

    def check(letter: list[LetterParagraph]) -> list[Rejection]:
        candidate = draft.model_copy(update={"letter": letter})
        found = _verify(resolved, cv_cfg, source, candidate, info)
        return [r for r in found if r.path.split("[")[0] == "letter"]

    try:
        return write_letter(
            context,
            api=OpenRouterClient(api_key),
            model=llm.model,
            temperature=llm.temperature,
            max_tokens=llm.max_tokens,
            max_repairs=llm.max_tool_calls,
            check=check,
        )
    except WriterError as exc:
        raise fail(f"{exc} ; utiliser --no-llm ou --no-letter") from None

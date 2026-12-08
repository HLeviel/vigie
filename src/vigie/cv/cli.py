"""Interface en ligne de commande : ``vigie cv check``, ``schema``, ``verify``, ``lines``, ``full``
``render``, ``context`` et ``make`` sans LLM (étapes 1 à 5 ; les autres commandes suivent).

Comme pour ``radar`` et ``match``, la sortie n'affiche que des compteurs, des noms de variables et
des positions : jamais le contenu du CV, ni un secret.
"""

import csv
import io
import json
import os
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from vigie.cv.config import CvConfig
from vigie.cv.draft_render import (
    LAYOUT_CONTROL,
    RenderedDraft,
    check_layout,
    output_stem,
    reformulation_lines,
    render_draft,
    report_json,
)
from vigie.cv.measure import DEFAULT_CACHE_PATH, LinesCache, Measures, measure
from vigie.cv.pipeline import Prepared, prepare
from vigie.cv.render import (
    Language,
    RenderError,
    full_cv_pdf,
    page1_fits,
    period,
    template_version,
)
from vigie.cv.schema import (
    Draft,
    DraftError,
    draft_json_schema_text,
    ensure_matches_cv,
    load_draft_file,
)
from vigie.cv.source import (
    UNKNOWN_MONTH,
    CvSource,
    CvSourceError,
    compare_with_profile,
    load_cv_file,
)
from vigie.cv.store import CvRun, CvRunStore
from vigie.cv.verify import OfferInfo, Rejection, verify_draft
from vigie.cv.writer import (
    PROMPT_VERSION,
    WriterError,
    WriterResult,
    write_draft,
)
from vigie.llm.openrouter import OpenRouterClient
from vigie.match.cli import _database
from vigie.match.config import MatchConfig
from vigie.match.embedders.base import EmbedderError, build_embedder
from vigie.match.profile import Profile, ProfileError, load_profile_file
from vigie.radar.config import ConfigError, RadarConfig, resolve_config
from vigie.radar.store import Store
from vigie.settings import Settings

app = typer.Typer(help="cv : CV adapté et lettre de motivation.", no_args_is_help=True)

ConfigOption = Annotated[
    Path | None, typer.Option("--config", help="Fichier de configuration YAML.")
]

DbOption = Annotated[Path | None, typer.Option("--db", help="Chemin de radar.db.")]


class Lang(StrEnum):
    FR = "fr"
    EN = "en"


LangOption = Annotated[
    Lang | None, typer.Option("--lang", help="Langue du CV (défaut : cv.language, sinon fr).")
]
DEFAULT_OUTPUT = Path("out/cv")

EXIT_CONFIG = 1
EXIT_REJECTIONS = 6  # au moins un rejet du vérificateur (comme le code 6 de `radar run`)
EXIT_TYPST = 7  # composition Typst impossible


def _fail(message: str, code: int = EXIT_CONFIG) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code)


@app.command()
def check(config: ConfigOption = None) -> None:
    """Vérifie ``cv.yaml``, sa cohérence avec ``profile.yaml`` et les secrets, sans réseau."""
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    cv_cfg = resolved.cv
    if cv_cfg is None:
        raise _fail("section cv absente de la configuration")
    typer.echo("configuration cv valide" + ("" if cv_cfg.enabled else " (désactivée)"))
    try:
        source = load_cv_file(cv_cfg.source)
    except CvSourceError as exc:
        raise _fail(str(exc)) from None
    typer.echo(
        f"CV de référence valide : {len(source.summary)} phrase(s) d'accroche, "
        f"{len(source.career)} emploi(s), {len(source.achievements)} accomplissement(s), "
        f"{len(source.skills_groups)} groupe(s) de compétences, {len(source.education)} "
        f"formation(s), {len(source.certifications)} certification(s), "
        f"{len(source.languages)} langue(s)"
    )
    typer.echo(f"empreinte du CV : {source.cv_hash[:12]}")
    unknown = source.unknown_dates()
    if unknown:
        noun = "date non renseignée" if unknown == 1 else "dates non renseignées"
        typer.echo(f"avertissement : {unknown} {noun}")
    _check_profile_consistency(resolved.match.profile if resolved.match else None, source)
    typer.echo(f"gabarit : version {template_version()}")
    try:
        for language in _languages(cv_cfg.language, None):
            if not page1_fits(source, language):
                raise _fail(
                    f"page 1 ({language}) : déborde sur une deuxième page ; raccourcir l'accroche, "
                    "les descriptions d'emploi ou les compétences de cv.yaml"
                )
            typer.echo(f"page 1 ({language}) : tient sur une page")
    except RenderError as exc:
        raise _fail(str(exc)) from None
    if cv_cfg.llm.enabled:
        missing = Settings().missing(["cv_llm"])
        if missing:
            raise _fail("rédaction LLM : variables manquantes : " + ", ".join(missing))
        typer.echo("rédaction LLM : activée (OpenRouter), secrets : présents")
    else:
        typer.echo("rédaction LLM : désactivée")


def _languages(cv_language: str, requested: Lang | None) -> list[Language]:
    if requested is not None:
        return [requested.value]
    return ["fr", "en"] if cv_language == "auto" else [cv_language]  # type: ignore[list-item]


def _write_private(path: Path, data: bytes) -> None:
    """Fichier en mode 0600 : le CV et ses mesures contiennent des données personnelles."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)


def _check_profile_consistency(profile_path: Path | None, source: CvSource) -> None:
    if profile_path is None:
        typer.echo("cohérence avec profile.yaml : non vérifiée (section match absente)")
        return
    try:
        profile = load_profile_file(profile_path)
    except ProfileError as exc:
        typer.echo(f"cohérence avec profile.yaml : non vérifiée ({exc})")
        return
    divergences = compare_with_profile(source, profile)
    if not divergences:
        typer.echo("cohérence avec profile.yaml : aucune divergence")
        return
    typer.echo(f"cohérence avec profile.yaml : {len(divergences)} divergence(s)")
    for line in divergences:
        typer.echo(f"  - {line}")


@app.command()
def schema(
    output: Annotated[
        Path | None, typer.Option("--output", help="Fichier de sortie (défaut : sortie standard).")
    ] = None,
) -> None:
    """Exporte le schéma JSON du brouillon (utile à la Skill et au LLM)."""
    text = draft_json_schema_text()
    if output is None:
        typer.echo(text, nl=False)
        return
    try:
        output.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(f"schéma du brouillon écrit : {len(text.splitlines())} ligne(s)")


def _profile_skills(profile: Profile) -> list[str]:
    skills = profile.skills
    return [*skills.must_have, *skills.nice_to_have, *skills.avoid]


def _load_draft(
    config: Path | None, brouillon: Path
) -> tuple[RadarConfig, CvConfig, CvSource, Draft]:
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    cv_cfg = resolved.cv
    if cv_cfg is None:
        raise _fail("section cv absente de la configuration")
    try:
        source = load_cv_file(cv_cfg.source)
        draft = load_draft_file(brouillon)
        ensure_matches_cv(draft, source.cv_hash)
    except (CvSourceError, DraftError) as exc:
        raise _fail(str(exc)) from None
    return resolved, cv_cfg, source, draft


def _offer_info(db: Path | None, draft: Draft, *, needed: bool) -> OfferInfo | None:
    """Noms propres de l'offre du brouillon ; la base n'est lue que si ``needed``."""
    if not needed:
        return None
    with _database(db, write=False) as store:
        found = store.offers_by_uid([draft.offer_uid])
    if not found:
        raise _fail("offre du brouillon introuvable dans la base")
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
            extra = _profile_skills(load_profile_file(resolved.match.profile))
        except ProfileError:
            typer.echo("profil non lu : vocabulaire de compétences réduit au CV et aux synonymes")
    return verify_draft(
        draft,
        source,
        offer=offer,
        key_max=cv_cfg.key_max,
        letter_max_words=cv_cfg.letter.max_words,
        extra_skills=extra,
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
            raise _fail(str(exc), EXIT_TYPST) from None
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
        raise _fail(str(exc), EXIT_TYPST) from None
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
        _write_private(output / f"{stem}.pdf", rendered.pdf)
        _write_private(output / f"{stem}.md", rendered.markdown.encode("utf-8"))
        _write_private(output / "brouillon.json", draft_json)
        _write_private(output / "rapport.json", report_json(rendered.report).encode("utf-8"))
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None


def _cv_setup(config: Path | None) -> tuple[RadarConfig, CvConfig, MatchConfig, CvSource]:
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    if resolved.cv is None:
        raise _fail("section cv absente de la configuration")
    if resolved.match is None:
        raise _fail("section match absente : les embeddings servent à la pertinence")
    try:
        return resolved, resolved.cv, resolved.match, load_cv_file(resolved.cv.source)
    except CvSourceError as exc:
        raise _fail(str(exc)) from None


def _prepare(
    uid: str, cv_cfg: CvConfig, match_cfg: MatchConfig, source: CvSource, store: Store
) -> Prepared:
    found = store.offers_by_uid([uid])
    if not found:
        raise _fail("offre introuvable dans la base")
    try:
        embedder = build_embedder(
            match_cfg.embeddings.provider,
            match_cfg.embeddings.model,
            **match_cfg.embeddings.options(),
        )
        return prepare(
            cv=source,
            cv_cfg=cv_cfg,
            match_cfg=match_cfg,
            store=store,
            offer=found[0],
            embedder=embedder,
            cache=LinesCache(DEFAULT_CACHE_PATH),
        )
    except (EmbedderError, ProfileError, RenderError) as exc:
        raise _fail(str(exc)) from None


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
    _, cv_cfg, match_cfg, source = _cv_setup(config)
    with _database(db, write=False) as store:
        prepared = _prepare(uid, cv_cfg, match_cfg, source, store)
    text = json.dumps(prepared.context, ensure_ascii=False, indent=2) + "\n"
    if output is None:
        typer.echo(text, nl=False)
        return
    try:
        _write_private(output, text.encode("utf-8"))
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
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
    output: Annotated[
        Path | None, typer.Option("--output", help="Fichier JSON (défaut : sortie standard).")
    ] = None,
) -> None:
    """Brouillon rédigé par le LLM et corrigé, sans rendu (privé : texte du brouillon).

    Le brouillon est vérifié et corrigé au plus `cv.llm.max_repairs` fois ; les rejets restants
    sont comptés (code 6) mais le fichier est écrit : `render` les remplacera ou retirera.
    """
    resolved, cv_cfg, match_cfg, source = _cv_setup(config)
    if not cv_cfg.llm.enabled:
        raise _fail("rédaction LLM désactivée (cv.llm.enabled) ; utiliser `make --no-llm`")
    with _database(db, write=False) as store:
        prepared = _prepare(uid, cv_cfg, match_cfg, source, store)
        offer = prepared.offer
        info = OfferInfo(offer.title, offer.company, offer.location_label)
        written = _write(resolved, cv_cfg, source, prepared, info)
    text = written.draft.model_dump_json(indent=2) + "\n"
    if output is None:
        typer.echo(text, nl=False)
    else:
        try:
            _write_private(output, text.encode("utf-8"))
        except OSError as exc:
            raise _fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(
        f"brouillon rédigé : {written.usage.calls} appel(s), {written.repairs} correction(s), "
        f"{len(written.rejections)} rejet(s) restant(s) "
        f"(premier jet : {written.first_rejections}), "
        f"{written.usage.prompt_tokens} jeton(s) en entrée, {written.usage.completion_tokens} "
        "en sortie",
        err=output is None,
    )
    if written.rejections:
        raise typer.Exit(EXIT_REJECTIONS)


@app.command()
def make(
    uid: Annotated[str, typer.Argument(help="`uid` de l'offre (voir le digest).")],
    config: ConfigOption = None,
    db: DbOption = None,
    no_llm: Annotated[
        bool, typer.Option("--no-llm", help="Sélection de base seule, textes sources.")
    ] = False,
    output: Annotated[Path, typer.Option("--output", help="Dossier de sortie.")] = DEFAULT_OUTPUT,
) -> None:
    """Contexte, brouillon, vérification et rendu d'un CV pour une offre.

    Sans LLM, le CV est la sélection de base (textes sources à l'identique). Mêmes codes de sortie
    que `render` : 0, 6 (substitution ou retrait), 1, 7. Une ligne est ajoutée à `cv_runs`
    (compteurs seulement) ; avec un état S3, elle n'est pas renvoyée (lecture seule, spec 13).
    """
    resolved, cv_cfg, match_cfg, source = _cv_setup(config)
    use_llm = cv_cfg.llm.enabled and not no_llm
    with _database(db, write=False) as store:
        prepared = _prepare(uid, cv_cfg, match_cfg, source, store)
        offer, draft = prepared.offer, prepared.draft
        info = OfferInfo(offer.title, offer.company, offer.location_label)
        written: WriterResult | None = None
        if use_llm:
            written = _write(resolved, cv_cfg, source, prepared, info)
            draft = written.draft
        content = _verify(resolved, cv_cfg, source, draft, info)
        try:
            first = (
                written.first_rejections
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
                llm=_llm_report(cv_cfg, written),
            )
        except RenderError as exc:
            raise _fail(str(exc), EXIT_TYPST) from None
        stem = output_stem(offer.company or offer.uid, date.today())
        _write_outputs(output, stem, rendered, draft.model_dump_json(indent=2).encode("utf-8"))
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
                prompt_version=PROMPT_VERSION if written is not None else "",
                layout=report["layout"],
                achievements=len(report["achievements"]),
                lines_free=report["page2"]["free_lines"],
                trimmed=trimmed,
                rejections_first=first,
                rejections_final=len(rendered.rejections),
                tokens_in=written.usage.prompt_tokens if written else 0,
                tokens_out=written.usage.completion_tokens if written else 0,
            )
        )
    typer.echo(
        f"CV produit {'par LLM' if written else 'sans LLM'} : 2 pages, "
        f"{len(report['achievements'])} accomplissement(s) "
        f"({report['layout']}), langue {prepared.language}, {report['page2']['free_lines']} "
        f"ligne(s) libres en page 2, {len(rendered.rejections)} rejet(s) ou retrait(s), "
        "4 fichier(s) écrits"
    )
    if written is not None:
        typer.echo(
            f"LLM : {written.usage.calls} appel(s), {written.repairs} correction(s), "
            f"{written.usage.prompt_tokens} jeton(s) en entrée, "
            f"{written.usage.completion_tokens} en sortie"
        )
    if rendered.rejections:
        raise typer.Exit(EXIT_REJECTIONS)


def _llm_report(cv_cfg: CvConfig, written: WriterResult | None) -> dict[str, object] | None:
    if written is None:
        return None
    return {
        "model": cv_cfg.llm.model or "",
        "prompt_version": PROMPT_VERSION,
        "calls": written.usage.calls,
        "tokens_in": written.usage.prompt_tokens,
        "tokens_out": written.usage.completion_tokens,
    }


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
        raise _fail("rédaction LLM : variables manquantes : " + ", ".join(missing))
    llm = cv_cfg.llm
    if settings.openrouter_api_key is None or llm.model is None:  # pragma: no cover - `missing`
        raise _fail("rédaction LLM : clé ou modèle manquant")  # et la config l'excluent déjà
    cache = LinesCache(DEFAULT_CACHE_PATH)

    def check(candidate: Draft) -> list[Rejection]:
        found = _verify(resolved, cv_cfg, source, candidate, info)
        found += check_layout(
            candidate, source, order=cv_cfg.order, key_max=cv_cfg.key_max, cache=cache
        )
        return found

    def lines_of(candidate: Draft) -> dict[str, int]:
        return reformulation_lines(
            candidate, source, order=cv_cfg.order, key_max=cv_cfg.key_max, cache=cache
        )

    try:
        return write_draft(
            prepared.context,
            prepared.draft,
            api=OpenRouterClient(settings.openrouter_api_key),
            model=llm.model,
            temperature=llm.temperature,
            max_tokens=llm.max_tokens,
            max_repairs=llm.max_repairs,
            check=check,
            measure_reformulations=lines_of,
        )
    except WriterError as exc:
        raise _fail(f"{exc} ; utiliser --no-llm ou changer de modèle") from None
    except RenderError as exc:
        raise _fail(str(exc), EXIT_TYPST) from None


def _load_source(config: Path | None) -> tuple[CvSource, str]:
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    if resolved.cv is None:
        raise _fail("section cv absente de la configuration")
    try:
        return load_cv_file(resolved.cv.source), resolved.cv.language
    except CvSourceError as exc:
        raise _fail(str(exc)) from None


def _measure(source: CvSource, language: Language) -> Measures:
    try:
        return measure(source, language, LinesCache(DEFAULT_CACHE_PATH))
    except RenderError as exc:
        raise _fail(str(exc)) from None


@app.command()
def lines(config: ConfigOption = None, lang: LangOption = None) -> None:
    """Lignes mesurées par accomplissement et budget de la page 2 (privé : données du CV)."""
    source, cv_language = _load_source(config)
    language = _languages(cv_language, lang)[0]
    result = _measure(source, language)
    budget = result.budget
    typer.echo(
        f"page 2 : {budget.lines} lignes disponibles ({budget.body_pt:.1f} pt), titre de section : "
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
    source, cv_language = _load_source(config)
    language = _languages(cv_language, lang)[0]
    try:
        if not page1_fits(source, language):
            raise _fail("page 1 : déborde sur une deuxième page (voir `vigie cv check`)")
        pdf = full_cv_pdf(source, language)
    except RenderError as exc:
        raise _fail(str(exc)) from None
    result = _measure(source, language)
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
        _write_private(output / f"cv-complet-{language}.pdf", pdf)
        _write_private(output / f"lignes-{language}.csv", buffer.getvalue().encode("utf-8"))
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(
        f"CV complet écrit : {len(source.achievements)} accomplissement(s), "
        f"{sum(result.lines.values())} ligne(s) mesurées, tableau des lignes en CSV"
    )

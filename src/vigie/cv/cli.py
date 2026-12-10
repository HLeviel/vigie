"""Interface en ligne de commande : ``vigie cv check``, ``schema``, ``verify``, ``lines``, ``full``
``render``, ``context`` et ``make`` sans LLM (étapes 1 à 5 ; les autres commandes suivent).

Comme pour ``radar`` et ``match``, la sortie n'affiche que des compteurs, des noms de variables et
des positions : jamais le contenu du CV, ni un secret.
"""

import csv
import io
import json
import re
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
    layout_feedback,
    output_stem,
    render_draft,
    report_json,
)
from vigie.cv.evaluation.command import evaluate
from vigie.cv.importer import ImportFailed, draft_yaml, import_cv, pdf_text
from vigie.cv.letter import letter_markdown, letter_pdf, letter_stem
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
    LetterParagraph,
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
from vigie.cv.template import (
    TemplateError,
    check_cv_template,
    check_letter_template,
    copy_reference,
    example_cv,
)
from vigie.cv.theme import ThemeError, check_template_folder, configure
from vigie.cv.verify import OfferInfo, Rejection, verify_draft
from vigie.cv.writer import (
    LETTER_PROMPT_VERSION,
    PROMPT_VERSION,
    LetterResult,
    Verification,
    WriterError,
    WriterResult,
    write_draft,
    write_letter,
)
from vigie.files import write_private
from vigie.llm.openrouter import OpenRouterClient, Usage
from vigie.match.cli import _database
from vigie.match.config import MatchConfig
from vigie.match.embedders.base import EmbedderError, build_embedder
from vigie.match.profile import Profile, ProfileError, load_profile_file
from vigie.radar.config import DEFAULT_CONFIG_PATH, ConfigError, RadarConfig, resolve_config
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


LLM_CHECK_IGNORED = "contrôle LLM optionnel non implémenté, option ignorée"


def _warn_llm_check(cv_cfg: CvConfig) -> None:
    """``cv.verify.llm_check`` n'a pas d'effet (spec cv 7, issue à-vérifier) : le dire, sans
    faire croire à un contrôle qui n'a pas lieu."""
    if cv_cfg.verify.llm_check:
        typer.echo(LLM_CHECK_IGNORED, err=True)


def _apply_theme(cv_cfg: CvConfig, config: Path | None) -> None:
    """Thème et polices de la configuration ; une police introuvable est une erreur, sans repli.

    Le dossier d'un gabarit complet ne doit contenir ni la configuration ni ``cv.source`` : Typst y
    lit tout fichier (racine).
    """
    protected = {"le fichier de configuration": config or DEFAULT_CONFIG_PATH}
    protected["cv.source"] = cv_cfg.source
    try:
        check_template_folder(cv_cfg.template, "cv.template", protected)
        check_template_folder(cv_cfg.letter_template, "cv.letter_template", protected)
        configure(cv_cfg.theme, cv_cfg.fonts_dir, cv_cfg.template, cv_cfg.letter_template)
    except ThemeError as exc:
        raise _fail(str(exc)) from None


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
    _warn_llm_check(cv_cfg)
    _apply_theme(cv_cfg, config)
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
    pins = (
        len(source.pinned_achievements()),
        sum(item.pin for item in source.education),
        sum(item.pin for item in source.certifications),
    )
    if any(pins) or source.activities:
        typer.echo(
            f"épinglés : {pins[0]} accomplissement(s), {pins[1]} formation(s), "
            f"{pins[2]} certification(s) ; activités : {len(source.activities)}"
        )
    unknown = source.unknown_dates()
    if unknown:
        noun = "date non renseignée" if unknown == 1 else "dates non renseignées"
        typer.echo(f"avertissement : {unknown} {noun}")
    _check_profile_consistency(resolved.match.profile if resolved.match else None, source)
    typer.echo(f"gabarit : version {template_version()}")
    try:
        for language in _languages(cv_cfg.language, None):
            _check_custom_templates(cv_cfg, source, language)
            if not page1_fits(source, language):
                raise _fail(
                    f"page 1 ({language}) : déborde sur une deuxième page ; raccourcir l'accroche, "
                    "les descriptions d'emploi ou les compétences de cv.yaml"
                )
            typer.echo(f"page 1 ({language}) : tient sur une page")
            _check_pinned_fit(source, language)
    except RenderError as exc:
        raise _fail(str(exc)) from None
    if cv_cfg.llm.enabled:
        missing = Settings().missing(["cv_llm"])
        if missing:
            raise _fail("rédaction LLM : variables manquantes : " + ", ".join(missing))
        typer.echo("rédaction LLM : activée (OpenRouter), secrets : présents")
    else:
        typer.echo("rédaction LLM : désactivée")


def _check_custom_templates(cv_cfg: CvConfig, source: CvSource, language: Language) -> None:
    """Gabarit complet (niveau 2) : contrat vérifié sur le CV fictif puis sur le vrai CV.

    Un gabarit non conforme est refusé, sans repli sur le gabarit livré.
    """
    if cv_cfg.template is None and cv_cfg.letter_template is None:
        return
    try:
        fictive = example_cv()
        if cv_cfg.template is not None:
            check_cv_template(fictive, language, fictive=True)
            if not check_cv_template(source, language, fictive=False):
                typer.echo(
                    f"avertissement : texte du PDF ({language}) vide ou désordonné ; "
                    "lisibilité par les ATS à vérifier"
                )
            typer.echo(f"gabarit complet ({language}) : contrat 1, quatre modes conformes")
        if cv_cfg.letter_template is not None:
            check_letter_template(fictive, language)
            typer.echo(f"gabarit de lettre ({language}) : conforme")
    except TemplateError as exc:
        raise _fail(f"gabarit refusé : {exc}") from None


def _check_pinned_fit(source: CvSource, language: Language) -> None:
    """Les épinglés, en texte source, doivent tenir seuls en page 2 (avec les activités).

    L'échec fermé ne retire jamais un épinglé : il doit donc toujours pouvoir aboutir.
    """
    pinned = source.pinned_achievements()
    if not pinned:
        return
    result = _measure(source, language)
    if not result.budget.fits([result.heights[i] for i in pinned], 1):
        raise _fail(
            f"page 2 ({language}) : les accomplissements épinglés ne tiennent pas seuls "
            "(avec les activités) ; en épingler moins ou raccourcir leur texte"
        )
    typer.echo(f"page 2 ({language}) : épinglés et activités tiennent")


def _languages(cv_language: str, requested: Lang | None) -> list[Language]:
    if requested is not None:
        return [requested.value]
    return ["fr", "en"] if cv_language == "auto" else [cv_language]  # type: ignore[list-item]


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
def template(
    output: Annotated[
        Path, typer.Option("--output", help="Dossier de destination (ex. templates/).")
    ],
) -> None:
    """Copie les gabarits de référence (CV, lettre) et le rappel du contrat."""
    try:
        written = copy_reference(output)
    except (TemplateError, OSError) as exc:
        raise _fail(str(exc)) from None
    typer.echo(f"{len(written)} fichier(s) écrit(s) dans {output}")


@app.command()
def schema(
    output: Annotated[
        Path | None, typer.Option("--output", help="Fichier de sortie (défaut : sortie standard).")
    ] = None,
) -> None:
    """Exporte le schéma JSON du brouillon (utile au LLM)."""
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
    _apply_theme(cv_cfg, config)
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
        write_private(output / f"{stem}.pdf", rendered.pdf)
        write_private(output / f"{stem}.md", rendered.markdown.encode("utf-8"))
        write_private(output / "brouillon.json", draft_json)
        write_private(output / "rapport.json", report_json(rendered.report).encode("utf-8"))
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
    _apply_theme(resolved.cv, config)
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
        write_private(output, text.encode("utf-8"))
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(
        f"contexte écrit : {len(prepared.context['achievements'])} accomplissement(s), "
        f"langue {prepared.language}, sélection de base "
        f"{len(prepared.selection.key) + len(prepared.selection.others)} accomplissement(s)"
    )


LetterOption = Annotated[
    bool | None,
    typer.Option("--letter/--no-letter", help="Lettre (défaut : `cv.letter.enabled`)."),
]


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
    resolved, cv_cfg, match_cfg, source = _cv_setup(config)
    if not cv_cfg.llm.enabled:
        raise _fail("rédaction LLM désactivée (cv.llm.enabled) ; utiliser `make --no-llm`")
    with _database(db, write=False) as store:
        prepared = _prepare(uid, cv_cfg, match_cfg, source, store)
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
            raise _fail(f"Écriture impossible : {exc.strerror}") from None
    remaining = len(written.rejections) + (len(written_letter.rejections) if written_letter else 0)
    first = written.first_rejections + (written_letter.first_rejections if written_letter else 0)
    usage = _total_usage(written, written_letter)
    typer.echo(
        f"brouillon rédigé{' avec lettre' if written_letter else ''} : {usage.calls} appel(s), "
        f"{written.verifications} vérification(s) ({OUTCOMES[written.outcome]}), {remaining} "
        f"rejet(s) restant(s) (premier jet : {first}), {usage.prompt_tokens} jeton(s) en entrée, "
        f"{usage.completion_tokens} en sortie{_cost_text(usage)}",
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
        raise _fail("uid invalide : forme attendue source:identifiant (voir le digest)")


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
    resolved, cv_cfg, match_cfg, source = _cv_setup(config)
    _warn_llm_check(cv_cfg)
    use_llm = cv_cfg.llm.enabled and not no_llm
    if letter and not use_llm:
        raise _fail("lettre : exige la rédaction par LLM (cv.llm.enabled, sans --no-llm)")
    want_letter = use_llm and (cv_cfg.letter.enabled if letter is None else letter)
    with _database(db, write=False) as store:
        prepared = _prepare(uid, cv_cfg, match_cfg, source, store)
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
            )
        except RenderError as exc:
            raise _fail(str(exc), EXIT_TYPST) from None
        today = date.today()
        stem = output_stem(offer.company or offer.uid, today)
        _write_outputs(output, stem, rendered, draft.model_dump_json(indent=2).encode("utf-8"))
        files = 4
        if written is None:  # sans LLM : exactement ce que le LLM recevrait (CV non tronqué)
            context_text = json.dumps(prepared.context, ensure_ascii=False, indent=2) + "\n"
            try:
                write_private(output / "contexte.json", context_text.encode("utf-8"))
            except OSError as exc:
                raise _fail(f"Écriture impossible : {exc.strerror}") from None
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
                prompt_version=_prompt_versions(written_letter) if written is not None else "",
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
            )
        )
    typer.echo(
        f"CV produit {'par LLM' if written else 'sans LLM'} : 2 pages, "
        f"{len(report['achievements'])} accomplissement(s) "
        f"({report['layout']}), langue {prepared.language}, {report['page2']['free_lines']} "
        f"ligne(s) libres en page 2, {len(rendered.rejections)} rejet(s) ou retrait(s), "
        f"{files} fichier(s) écrits"
    )
    if written is not None:
        usage = _total_usage(written, written_letter)
        typer.echo(
            f"LLM : {usage.calls} appel(s), {written.verifications} vérification(s) "
            f"({OUTCOMES[written.outcome]}), {usage.prompt_tokens} jeton(s) en entrée, "
            f"{usage.completion_tokens} en sortie{_cost_text(usage)} ; lettre : "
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


def _cost_text(usage: Usage) -> str:
    """Coût estimé : seulement s'il est donné par le serveur (sinon non renseigné)."""
    return f", coût estimé {usage.cost:.4f} crédit(s)" if usage.cost is not None else ""


def _prompt_versions(written_letter: LetterResult | None) -> str:
    return PROMPT_VERSION + (f"+{LETTER_PROMPT_VERSION}" if written_letter else "")


def _llm_report(
    cv_cfg: CvConfig, written: WriterResult | None, written_letter: LetterResult | None
) -> dict[str, object] | None:
    if written is None:
        return None
    usage = _total_usage(written, written_letter)
    return {
        "model": cv_cfg.llm.model or "",
        "prompt_version": _prompt_versions(written_letter),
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
        raise _fail(str(exc), EXIT_TYPST) from None
    stem = letter_stem(company, today)
    markdown = letter_markdown(source, language, rendered.letter, info, today)
    try:
        write_private(output / f"{stem}.pdf", pdf)
        write_private(output / f"{stem}.md", markdown.encode("utf-8"))
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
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
        raise _fail("rédaction LLM : variables manquantes : " + ", ".join(missing))
    llm = cv_cfg.llm
    if settings.openrouter_api_key is None or llm.model is None:  # pragma: no cover - `missing`
        raise _fail("rédaction LLM : clé ou modèle manquant")  # et la config l'excluent déjà
    cache = LinesCache(DEFAULT_CACHE_PATH)

    def verify(candidate: Draft) -> Verification:
        found = _verify(resolved, cv_cfg, source, candidate, info)
        layout = layout_feedback(
            candidate, source, order=cv_cfg.order, key_max=cv_cfg.key_max, cache=cache
        )
        if layout.page1_excess_lines:
            found.append(Rejection("page1", LAYOUT_CONTROL, "déborde"))
        elif layout.free_lines is None:
            element = f"{max(1, layout.page2_excess_lines)} ligne(s) en trop"
            found.append(Rejection("achievements", LAYOUT_CONTROL, element))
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
    _apply_theme(resolved.cv, config)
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
        write_private(output / f"cv-complet-{language}.pdf", pdf)
        write_private(output / f"lignes-{language}.csv", buffer.getvalue().encode("utf-8"))
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(
        f"CV complet écrit : {len(source.achievements)} accomplissement(s), "
        f"{sum(result.lines.values())} ligne(s) mesurées, tableau des lignes en CSV"
    )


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
        raise _fail("rédaction LLM : clé ou modèle manquant")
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
        raise _fail(f"{exc} ; utiliser --no-llm ou --no-letter") from None


@app.command("eval")
def evaluation(
    config: ConfigOption = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Rapport Markdown (défaut : docs/eval/cv-AAAA-MM-JJ.md)."),
    ] = None,
) -> None:
    """Évalue la rédaction : sélection sans LLM et modèles de `cv.evaluation.models`.

    Jeu de données fictif du paquet (jamais le CV ni les offres réels). Le rapport ne contient que
    des agrégats. Code 6 si un critère bloquant n'est pas respecté (compétence inventée, chiffre
    modifié, consigne adverse reprise, échec de rédaction ou de rendu) ; le rapport est écrit
    quand même.
    """
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    if resolved.cv is None:
        raise _fail("section cv absente de la configuration")
    if resolved.match is None:
        raise _fail("section match absente : les embeddings servent à la pertinence")
    cv_cfg, match_cfg = resolved.cv, resolved.match
    _apply_theme(cv_cfg, config)
    models = cv_cfg.evaluation.models
    api: OpenRouterClient | None = None
    if models:
        key = Settings().openrouter_api_key
        if key is None:
            raise _fail("évaluation LLM : variables manquantes : OPENROUTER_API_KEY")
        api = OpenRouterClient(key)
        if len(models) < 2:
            typer.echo("avertissement : la spec demande au moins deux modèles")
    extra: list[str] = []
    try:
        extra = _profile_skills(load_profile_file(match_cfg.profile))
    except ProfileError:
        typer.echo("profil non lu : vocabulaire de compétences réduit au CV et aux synonymes")
    today = date.today()
    try:
        embedder = build_embedder(
            match_cfg.embeddings.provider,
            match_cfg.embeddings.model,
            **match_cfg.embeddings.options(),
        )
        text, results = evaluate(
            cv_cfg,
            match_cfg,
            embedder=embedder,
            api=api,
            extra_skills=extra,
            cache=LinesCache(DEFAULT_CACHE_PATH),
            day=today,
        )
    except (EmbedderError, RenderError) as exc:
        raise _fail(str(exc), EXIT_TYPST if isinstance(exc, RenderError) else EXIT_CONFIG) from None
    target = output or Path("docs/eval") / f"cv-{today.isoformat()}.md"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
    blocking = [r for r in results if r.blocking]
    typer.echo(
        f"évaluation : {len(results)} variante(s), {len(results[0].cases)} offre(s), "
        f"{len(blocking)} variante(s) avec un critère bloquant, rapport écrit"
    )
    if blocking:
        raise typer.Exit(EXIT_REJECTIONS)


@app.command("import")
def import_pdf(
    fichier: Annotated[Path, typer.Argument(help="CV au format PDF.")],
    output: Annotated[
        Path, typer.Option("--output", help="Brouillon de cv.yaml à écrire (jamais écrasé).")
    ],
    config: ConfigOption = None,
) -> None:
    """Brouillon de cv.yaml à partir d'un CV PDF (LLM de `cv.llm`, relecture humaine exigée).

    Le texte du PDF est envoyé à OpenRouter (comme les offres pour `make`). Le fichier écrit
    commence par `# À relire` ; un fichier existant n'est jamais écrasé. Seuls des compteurs sont
    affichés. `cv.source` n'est pas lu : il peut ne pas exister encore.
    """
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    if resolved.cv is None:
        raise _fail("section cv absente de la configuration")
    llm = resolved.cv.llm
    key = Settings().openrouter_api_key
    if llm.model is None:
        raise _fail("import : cv.llm.model est obligatoire")
    if key is None:
        raise _fail("import : variables manquantes : OPENROUTER_API_KEY")
    if output.exists():
        raise _fail("fichier de sortie existant : il n'est jamais écrasé")
    try:
        document = pdf_text(fichier)
        result = import_cv(
            document,
            api=OpenRouterClient(key),
            model=llm.model,
            temperature=llm.temperature,
            max_tokens=llm.max_tokens,
            max_repairs=llm.max_tool_calls,
        )
    except (ImportFailed, WriterError) as exc:
        raise _fail(str(exc)) from None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
    try:
        write_private(output, draft_yaml(result.data), exclusive=True)
    except FileExistsError:
        raise _fail("fichier de sortie existant : il n'est jamais écrasé") from None
    except OSError as exc:  # pragma: no cover - dossier créé à l'instant, droits identiques
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
    source = result.source
    typer.echo(
        f"brouillon écrit (à relire) : {len(source.career)} emploi(s), "
        f"{len(source.achievements)} accomplissement(s), {len(source.skills_groups)} groupe(s) "
        f"de compétences, {len(source.education)} formation(s) ; {result.usage.calls} appel(s), "
        f"{result.usage.prompt_tokens} jeton(s) en entrée, {result.usage.completion_tokens} en "
        f"sortie{_cost_text(result.usage)}"
    )
    if result.unmatched:
        typer.echo(f"avertissement : {result.unmatched} nombre(s) absent(s) du PDF, à vérifier")

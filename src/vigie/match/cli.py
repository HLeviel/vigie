"""Interface en ligne de commande : ``vigie match check`` (étape 1 ; les autres commandes suivent).

Comme pour ``radar``, la sortie n'affiche que des compteurs et des noms de variables : jamais le
contenu du profil, ni un secret.
"""

import importlib.util
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from vigie.exit_codes import EXIT_CONFIG, EXIT_MATCH
from vigie.match.config import DEFAULT_BEDROCK_DIMENSION, MatchConfig
from vigie.match.console import describe_match
from vigie.match.embedders.base import Embedder, EmbedderError, build_embedder
from vigie.match.embedders.bedrock import ACCEPTED_FORMS, is_supported_model
from vigie.match.evaluation.csvio import CsvError, export_csv, read_import
from vigie.match.evaluation.dataset import (
    MIN_LABELED,
    MIN_RELEVANT,
    load_from_store,
    sample_for_labeling,
    stats,
)
from vigie.match.evaluation.report import render_markdown, render_svg
from vigie.match.evaluation.runner import evaluate
from vigie.match.judge.base import Judge, JudgeError, build_judge
from vigie.match.judge.prompt import PROMPT_VERSION
from vigie.match.llm_stage import llm_key
from vigie.match.profile import Profile, ProfileError, load_match_profile
from vigie.match.runner import run_match
from vigie.match.scoring import ScoreDetails, scoring_key
from vigie.match.store import EmbeddingStore, LabelStore, ScoreStore
from vigie.match.text import clean_text, truncate
from vigie.radar.config import ConfigError, resolve_config
from vigie.radar.database import description_source, open_database
from vigie.radar.descriptions import describe, load_provided_descriptions
from vigie.radar.models import Offer
from vigie.settings import Settings

app = typer.Typer(help="match : score d'adéquation offre / profil.", no_args_is_help=True)

ConfigOption = Annotated[
    Path | None, typer.Option("--config", help="Fichier de configuration YAML.")
]
DbOption = Annotated[Path | None, typer.Option("--db", help="Chemin de radar.db.")]


def _fail(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(EXIT_CONFIG)


@app.command()
def check(config: ConfigOption = None) -> None:
    """Vérifie le profil, la section ``match`` et les secrets, sans appel réseau."""
    try:
        cfg = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    match = cfg.match
    if match is None:
        raise _fail("section match absente de la configuration")
    typer.echo("configuration match valide" + ("" if match.enabled else " (désactivée)"))
    try:
        profile = load_match_profile(match)
    except ProfileError as exc:
        raise _fail(str(exc)) from None
    skills = profile.skills
    typer.echo(
        f"profil valide : {len(profile.target_roles)} rôle(s) cible, "
        f"{len(skills.must_have)} compétence(s) maîtrisée(s), "
        f"{len(skills.nice_to_have)} en acquisition, {len(skills.avoid)} à éviter, "
        f"{len(profile.career.achievements)} mission(s) du CV"
    )
    typer.echo(f"empreinte du profil : {profile.profile_hash[:12]}")
    typer.echo(f"embeddings : fournisseur {match.embeddings.provider}")
    if match.embeddings.provider == "local":
        # sans importer la bibliothèque (lourde) ni charger de modèle : aucun appel réseau
        if importlib.util.find_spec("sentence_transformers") is None:
            raise _fail("embeddings local : installer l'extra « local » (uv sync --extra local)")
        typer.echo("embeddings local : sentence-transformers installé (modèle non vérifié ici)")
    elif match.embeddings.provider == "openrouter":
        typer.echo(
            f"embeddings openrouter : dimension {match.embeddings.dimensions} "
            "(le modèle n'est pas vérifié ici : aucun appel réseau)"
        )
    else:
        if not is_supported_model(match.embeddings.model):
            raise _fail(
                "embeddings bedrock : modèle non pris en charge, seul Cohere Embed v4 l'est "
                f"({ACCEPTED_FORMS})"
            )
        typer.echo(
            "embeddings bedrock : Cohere Embed v4, dimension "
            f"{match.embeddings.dimensions or DEFAULT_BEDROCK_DIMENSION}, authentification par "
            "OIDC (rien à vérifier ici)"
        )

    # Embeddings OpenRouter (principal ou candidat d'évaluation) : la clé est exigée (spec 1.4).
    entries = [match.embeddings, *match.evaluation.candidates]
    if any(entry.provider == "openrouter" for entry in entries):
        missing = Settings().missing(["embeddings_openrouter"])
        if missing:
            raise _fail("embeddings openrouter : variables manquantes : " + ", ".join(missing))
        typer.echo("embeddings openrouter : secrets présents")
    for candidate in match.evaluation.candidates:
        if candidate.provider == "bedrock" and not is_supported_model(candidate.model):
            raise _fail(
                "candidat bedrock : modèle non pris en charge, seul Cohere Embed v4 l'est "
                f"({ACCEPTED_FORMS})"
            )
    if match.evaluation.candidates:
        typer.echo(f"évaluation : {len(match.evaluation.candidates)} candidat(s) d'embeddings")
    settings = Settings()
    if match.llm.enabled:
        missing = settings.missing(["llm_openrouter"])
        if missing:
            raise _fail("étage LLM : variables manquantes : " + ", ".join(missing))
        typer.echo(f"étage LLM : activé (OpenRouter, prompt {PROMPT_VERSION}), secrets : présents")
    else:
        typer.echo("étage LLM : désactivé")


# --- étiquetage et évaluation (lot M2) ---------------------------------------------------------

MIN_FOR_EVAL = 10  # en dessous, le découpage réglage/mesure n'a pas de sens
ANSWERS = {"p": "pertinent", "m": "peut-être", "n": "non pertinent"}


def _match_enabled(config: Path | None) -> bool:
    try:
        cfg = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    return cfg.match is not None and cfg.match.enabled


def _match_setup(config: Path | None) -> tuple[MatchConfig, Profile]:
    try:
        cfg = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    if cfg.match is None:
        raise _fail("section match absente de la configuration")
    try:
        return cfg.match, load_match_profile(cfg.match)
    except ProfileError as exc:
        raise _fail(str(exc)) from None


@app.command()
def score(
    config: ConfigOption = None,
    db: DbOption = None,
    all_: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Recalcule toutes les offres non filtrées, même déjà scorées ou notifiées.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="N'écrit rien (ni scores ni cache) ; les appels payants ont tout de même lieu.",
        ),
    ] = False,
    if_enabled: Annotated[
        bool,
        typer.Option(
            "--if-enabled",
            help="Ne fait rien (code 0) si le module match est absent ou désactivé.",
        ),
    ] = False,
) -> None:
    """Score les offres non scorées (ou toutes) ; n'affiche que des compteurs."""
    if if_enabled and not _match_enabled(config):
        typer.echo("match : désactivé, rien à scorer")
        return
    match, _profile = _match_setup(config)
    with open_database(db, write=not dry_run) as store:
        target = store.memory_copy() if dry_run else store
        # Les lignes de rapport sont rattachées à la dernière exécution de radar (spec match 10).
        run_id = target.last_run_id() or uuid.uuid4().hex
        now = datetime.now(UTC)
        loaded = load_provided_descriptions(target, description_source(), now=now)
        report = run_match(match, target, run_id=run_id, all_offers=all_)
        if run_id == target.last_run_id():
            if loaded is not None:
                target.merge_run_source(run_id, loaded.as_source_report())
            target.merge_run_source(run_id, report.as_source_report())
            for extra_row in (report.embeddings_source_report(), report.llm_source_report()):
                if extra_row is not None:
                    target.add_run_source(run_id, extra_row)  # totaux de l'exécution : remplacés
        if dry_run:
            target.close()
        else:
            store.commit()
    if loaded is not None:
        typer.echo(describe(loaded))
    typer.echo(describe_match(report))
    if dry_run:
        typer.echo("dry-run : rien n'a été écrit")
    if report.any_failure:
        raise typer.Exit(EXIT_MATCH)


def _print_details(label: str, score_: float, details_json: str) -> None:
    typer.echo(f"\n{label} : {score_:.1f}/100")
    raw = json.loads(details_json)
    if "assessment" in raw:  # étage LLM : évaluation (forces, écarts, risques), score hybride
        assessment = raw["assessment"]
        typer.echo(f"recommandation : {clean_text(str(assessment.get('recommendation', '')))}")
        for name in ("strengths", "gaps", "risks"):
            for sentence in assessment.get(name, []):
                typer.echo(f"  {name} : {clean_text(str(sentence))}")
        typer.echo(f"score hybride d'origine : {raw.get('hybrid_score')}")
        return
    details = ScoreDetails.model_validate(raw)
    typer.echo(
        f"exclue : {'oui' if details.excluded else 'non'} ; confiance : {details.confidence}"
    )
    if details.reasons:
        typer.echo("raisons : " + ", ".join(details.reasons))
    for code, points in sorted(details.penalties.items()):
        typer.echo(f"pénalité {code} : -{points:g}")
    typer.echo(f"sémantique : {details.semantic} ; lexical : {details.lexical}")
    typer.echo("compétences obligatoires trouvées : " + ", ".join(details.found_must_have))
    typer.echo("compétences obligatoires manquantes : " + ", ".join(details.missing_must_have))
    typer.echo("compétences souhaitées trouvées : " + ", ".join(details.found_nice_to_have))
    if details.closest_profile_text is not None:
        closest = details.closest_profile_text
        where = {
            "role": f" n°{closest.index + 1}",
            "mission": f" {closest.mission_id} (version {closest.version_id})",
        }.get(closest.kind, "")
        typer.echo(f"texte du profil le plus proche : {closest.kind}{where}")


@app.command()
def explain(
    uid: Annotated[str, typer.Argument(help="`uid` de l'offre (voir le digest).")],
    config: ConfigOption = None,
    db: DbOption = None,
) -> None:
    """Détail du score d'une offre. PRIVÉ : affiche l'offre et des données du profil."""
    match, profile = _match_setup(config)
    with open_database(db, write=False) as store:
        found = store.offers_by_uid([uid])
        if not found:
            raise _fail("offre inconnue")
        _show(found[0], 1, 1)
        hybrid = scoring_key(match, profile, match.embeddings.embedder_name)
        keys = [("score hybride", hybrid)]
        if match.llm.enabled and match.llm.model is not None:
            keys.append(("évaluation LLM", llm_key(match.llm, profile, hybrid.min_score)))
        shown = 0
        for label_, key in keys:
            got = ScoreStore(store).get_many([uid], key).get(uid)
            if got is not None:
                _print_details(label_, got[0], got[1])
                shown += 1
    if not shown:
        raise _fail(
            "aucun score pour cette offre avec la configuration courante : `vigie match score`"
        )


def _show(offer: Offer, position: int, total: int) -> None:
    """Affiche une offre réelle (donnée privée, texte nettoyé : aucun caractère de contrôle)."""
    typer.echo(f"\n[{position}/{total}] {clean_text(offer.source)}")
    typer.echo(truncate(clean_text(offer.title), 200))
    where = " · ".join(
        part
        for part in (clean_text(offer.company or ""), clean_text(offer.location_label or ""))
        if part
    )
    if where:
        typer.echo(where)
    typer.echo(truncate(clean_text(offer.usage_description), 400) or "(pas de description)")


@app.command()
def label(
    config: ConfigOption = None,
    db: DbOption = None,
    n: Annotated[
        int | None,
        typer.Option("--n", min=1, help="Nombre d'offres (20 en interactif, 50 en export)."),
    ] = None,
    relabel: Annotated[
        bool,
        typer.Option(
            "--relabel", help="Réannote des offres déjà annotées (la nouvelle étiquette remplace)."
        ),
    ] = False,
    export: Annotated[
        Path | None, typer.Option("--export", help="Écrit un CSV à annoter dans un tableur.")
    ] = None,
    import_: Annotated[
        list[Path] | None,
        typer.Option("--import", help="Importe un CSV annoté (option répétable)."),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Avec --import : compteurs seulement, rien d'écrit.")
    ] = False,
) -> None:
    """Annote des offres réelles : en interactif, par CSV (--export puis --import).

    Affiche ou exporte des offres réelles : à utiliser en local ou dans le dépôt privé. Les
    annotations ne dépendent pas de la version du profil : on ne réannote qu'à la demande.
    """
    if export is not None and import_:
        raise _fail("--export et --import sont exclusifs")
    if dry_run and not import_:
        raise _fail("--dry-run s'utilise avec --import")
    if import_ and (n is not None or relabel):
        raise _fail("--n et --relabel ne s'appliquent pas à --import")
    match, profile = _match_setup(config)
    key = scoring_key(match, profile, match.embeddings.embedder_name)
    if import_:
        _import_labels(db, profile, import_, dry_run)
        return
    with open_database(db, write=False) as store:
        labels = LabelStore(store)
        done = set(labels.latest())
        count = n if n is not None else (50 if export is not None else 20)
        if relabel:
            seed = f"relabel:{len(done)}:{labels.newest()}"  # un autre tirage après chaque passe
            sample = sample_for_labeling(store, key, count, set(), seed, only=done)
        else:
            sample = sample_for_labeling(store, key, count, done)
        if not sample:
            typer.echo("aucune offre annotée à revoir" if relabel else "aucune offre à annoter")
            return
        if export is not None:
            written = export_csv(sample, export)
            typer.echo(f"{written} offre(s) exportée(s) dans {export.name} (UTF-8, séparateur ;)")
            return
    _label_interactively(db, sample, profile)


def _label_interactively(db: Path | None, sample: list[Offer], profile: Profile) -> None:
    with open_database(db, write=True) as store:
        labels = LabelStore(store)
        added = 0
        for position, offer in enumerate(sample, start=1):
            _show(offer, position, len(sample))
            while True:
                answer = typer.prompt(
                    "p pertinent, m peut-être, n non pertinent, s passer, q quitter"
                )
                answer = answer.strip().lower()
                if answer in {*ANSWERS, "s", "q"}:
                    break
            if answer == "q":
                break
            if answer in ANSWERS:
                labels.put(offer.uid, profile.profile_hash, ANSWERS[answer], datetime.now(UTC))
                store.commit()
                added += 1
        total = stats(load_from_store(store))
    typer.echo(_summary_line(added, total.total, total.relevant))


def _summary_line(added: int, total: int, relevant: int) -> str:
    return (
        f"{added} étiquette(s) posée(s) ; total {total} dont {relevant} pertinente(s) "
        f"(objectif : {MIN_LABELED} dont {MIN_RELEVANT})"
    )


def _import_labels(db: Path | None, profile: Profile, files: list[Path], dry_run: bool) -> None:
    """Importe un ou plusieurs CSV annotés ; les erreurs sont signalées par ligne et motif, jamais
    par contenu, et n'empêchent pas l'import des autres lignes."""
    with open_database(db, write=not dry_run) as store:
        labels = LabelStore(store)
        now = datetime.now(UTC)
        read = annotated = skipped = failed = 0
        for file in files:
            try:
                parsed = read_import(file)
            except CsvError as exc:
                raise _fail(f"{file.name} : {exc}") from None
            known = store.existing_uids(list({row.uid for row in parsed.rows}))
            errors = list(parsed.errors)
            for row in parsed.rows:
                if row.uid not in known:
                    errors.append((row.line, "uid inconnu"))
                    continue
                annotated += 1
                if not dry_run:
                    labels.put(row.uid, profile.profile_hash, row.label, now)
            for line, reason in sorted(errors):
                typer.echo(f"{file.name} ligne {line} : {reason}", err=True)
            read += parsed.read
            skipped += parsed.skipped
            failed += len(errors)
        total = stats(load_from_store(store))
    typer.echo(
        f"lignes lues : {read}, annotées : {annotated}, ignorées (non annotées) : {skipped}, "
        f"en erreur : {failed}" + (" (dry-run : rien d'écrit)" if dry_run else "")
    )
    typer.echo(_summary_line(annotated if not dry_run else 0, total.total, total.relevant))


def _embedders(match: MatchConfig) -> list[Embedder]:
    """Modèle configuré puis candidats, sans doublon."""
    wanted = [match.embeddings, *match.evaluation.candidates]
    seen: set[str] = set()
    built: list[Embedder] = []
    for entry in wanted:
        if entry.embedder_name in seen:  # deux dimensions d'un même modèle sont deux candidats
            continue
        seen.add(entry.embedder_name)
        try:
            built.append(build_embedder(entry.provider, entry.model, **entry.options()))
        except EmbedderError as exc:
            raise _fail(f"embeddings : {exc}") from None
    return built


def _judges(match: MatchConfig) -> list[Judge]:
    """Un juge par modèle OpenRouter configuré (``llm.model`` puis ``evaluation.llm_models``).

    Sans modèle ou sans clé, les variantes LLM sont simplement ignorées (message, pas d'erreur)."""
    models = [m for m in dict.fromkeys([match.llm.model or "", *match.evaluation.llm_models]) if m]
    if not models:
        return []
    settings = Settings()
    if settings.missing(["llm_openrouter"]):
        typer.echo("variantes hybrid+llm ignorées : OPENROUTER_API_KEY absente")
        return []
    try:
        return [build_judge(match.llm, settings, model=model) for model in models]
    except JudgeError as exc:
        raise _fail(f"étage LLM : {exc}") from None


@app.command("eval")
def eval_(
    config: ConfigOption = None,
    db: DbOption = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Rapport Markdown (le SVG est écrit à côté)."),
    ] = None,
    llm: Annotated[
        bool,
        typer.Option(
            "--llm/--no-llm",
            help="Évalue aussi hybrid+llm (modèles OpenRouter configurés ; appels payants).",
        ),
    ] = True,
) -> None:
    """Évalue les variantes de classement sur le jeu annoté et écrit un rapport publiable."""
    match, profile = _match_setup(config)
    with open_database(db, write=True) as store:
        items = load_from_store(store)
        other = LabelStore(store).count_other_profiles(profile.profile_hash)
        if other:
            typer.echo(
                f"{other} étiquette(s) posée(s) sous une autre version du profil : conservées"
            )
        if len(items) < MIN_FOR_EVAL:
            raise _fail(
                f"{len(items)} offre(s) annotée(s) : au moins {MIN_FOR_EVAL} sont nécessaires "
                f"(objectif : {MIN_LABELED}, dont {MIN_RELEVANT} pertinentes) ; "
                "utiliser `vigie match label`"
            )
        embedders = _embedders(match)
        judges = _judges(match) if llm else []
        try:
            result = evaluate(
                profile, match, items, embedders, EmbeddingStore(store), judges=judges, db=store
            )
        except EmbedderError as exc:
            raise _fail(f"embeddings : {exc}") from None
        store.commit()
    date = result.generated_at.strftime("%Y-%m-%d")
    target = output or Path(f"match-{date}.md")
    svg = target.with_suffix(".svg")
    target.write_text(render_markdown(result, svg.name), encoding="utf-8")
    svg.write_text(render_svg(result), encoding="utf-8")
    typer.echo(
        f"rapport écrit : {result.dataset.total} offres annotées, {len(result.variants)} variantes"
        + ("" if result.dataset.meets_goal else " (jeu insuffisant : voir l'avertissement)")
    )

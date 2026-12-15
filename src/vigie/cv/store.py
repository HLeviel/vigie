"""Tables ``cv_runs`` et ``relevance`` (section 14 de la spec ``cv``).

``cv_runs`` : une ligne par CV produit. ``relevance`` : cache de la pertinence par modèle de
décision. Compteurs, identifiants et empreintes seulement : aucun texte d'offre, de CV ou de
brouillon n'est stocké.
"""

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from vigie.radar.store import Store


@dataclass(frozen=True)
class CvRun:
    uid: str
    cv_hash: str
    mode: str  # no-llm, cli ou skill
    model: str  # vide sans LLM
    prompt_version: str  # vide sans LLM
    layout: str  # chronological ou key_first
    achievements: int
    lines_free: int
    trimmed: int  # accomplissements retirés pour débordement
    rejections_first: int
    rejections_final: int
    tokens_in: int = 0
    tokens_out: int = 0
    relevance_provider: str = ""  # jev ou embeddings
    relevance_model: str = ""  # version datée renvoyée par l'API (jev), sinon vide
    relevance_calls: int = 0
    relevance_tokens: int = 0  # `usage.input_tokens` cumulés
    relevance_cost: float | None = None  # `usage.cost` cumulé, ``None`` si jamais renvoyé
    relevance_unanswered: int = 0  # questions non répondues (jamais écrites en cache)
    offer_description: str = ""  # « complète » (fournie) ou « extrait » (migration 9)


class CvRunStore:
    def __init__(self, store: Store) -> None:
        self._conn: sqlite3.Connection = store.connection

    def add(self, run: CvRun, now: datetime | None = None) -> None:
        when = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        self._conn.execute(
            "INSERT INTO cv_runs (uid, cv_hash, mode, model, prompt_version, created_at, layout, "
            "achievements, lines_free, trimmed, rejections_first, rejections_final, tokens_in, "
            "tokens_out, relevance_provider, relevance_model, relevance_calls, relevance_tokens, "
            "relevance_cost, relevance_unanswered, offer_description) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run.uid,
                run.cv_hash,
                run.mode,
                run.model,
                run.prompt_version,
                when,
                run.layout,
                run.achievements,
                run.lines_free,
                run.trimmed,
                run.rejections_first,
                run.rejections_final,
                run.tokens_in,
                run.tokens_out,
                run.relevance_provider,
                run.relevance_model,
                run.relevance_calls,
                run.relevance_tokens,
                run.relevance_cost,
                run.relevance_unanswered,
                run.offer_description,
            ),
        )

    def list_for(self, uid: str) -> list[CvRun]:
        rows = self._conn.execute(
            "SELECT uid, cv_hash, mode, model, prompt_version, layout, achievements, lines_free, "
            "trimmed, rejections_first, rejections_final, tokens_in, tokens_out, "
            "relevance_provider, relevance_model, relevance_calls, relevance_tokens, "
            "relevance_cost, relevance_unanswered, offer_description "
            "FROM cv_runs WHERE uid = ? ORDER BY id",
            (uid,),
        ).fetchall()
        return [CvRun(**dict(row)) for row in rows]

    def count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM cv_runs").fetchone()[0])


_DATED = re.compile(r"-\d{8}$")


@dataclass(frozen=True)
class CachedValue:
    value: float
    confidence: float | None


class RelevanceStore:
    """Cache de la pertinence : une ligne par (offre, version ou puce, texte, modèle, question).

    Le ``model`` stocké est la **version datée** renvoyée par l'API (``typesafe/jev-1.14-20261014``
    pour ``typesafe/jev-1.14``) : si elle change, les valeurs en cache ne sont plus réutilisées.
    """

    def __init__(self, store: Store) -> None:
        self._conn: sqlite3.Connection = store.connection

    def latest_model(self, configured: str) -> str | None:
        """Version datée la plus récemment enregistrée pour l'identifiant épinglé configuré."""
        rows = self._conn.execute(
            "SELECT model FROM relevance WHERE model = ? OR model LIKE ? ESCAPE '\\' "
            "ORDER BY created_at DESC, rowid DESC",
            (
                configured,
                configured.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "-%",
            ),
        ).fetchall()
        for (model,) in rows:
            if model == configured or _DATED.search(model[len(configured) :]):
                return str(model)
        return None

    def get_many(
        self,
        uid: str,
        offer_hash: str,
        items: Iterable[tuple[str, str]],
        *,
        model: str,
        question: str,
        questions_version: str,
    ) -> dict[str, CachedValue]:
        """Valeurs en cache pour ``(item, text_hash)`` ; clé de sortie : ``item``."""
        found: dict[str, CachedValue] = {}
        for item, text_hash in items:
            row = self._conn.execute(
                "SELECT value, confidence FROM relevance WHERE uid = ? AND offer_hash = ? AND "
                "item = ? AND text_hash = ? AND model = ? AND question = ? "
                "AND questions_version = ?",
                (uid, offer_hash, item, text_hash, model, question, questions_version),
            ).fetchone()
            if row is not None:
                found[item] = CachedValue(float(row[0]), None if row[1] is None else float(row[1]))
        return found

    def put(
        self,
        uid: str,
        offer_hash: str,
        item: str,
        text_hash: str,
        model: str,
        question: str,
        questions_version: str,
        value: float,
        confidence: float | None,
        now: datetime | None = None,
    ) -> None:
        when = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        self._conn.execute(
            "INSERT OR REPLACE INTO relevance (uid, offer_hash, item, text_hash, model, question, "
            "questions_version, value, confidence, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid,
                offer_hash,
                item,
                text_hash,
                model,
                question,
                questions_version,
                value,
                confidence,
                when,
            ),
        )

    def count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM relevance").fetchone()[0])

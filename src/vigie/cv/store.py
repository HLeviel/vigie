"""Table ``cv_runs`` (section 14 de la spec ``cv``) : une ligne par CV produit.

Compteurs et identifiants seulement : aucun texte d'offre, de CV ou de brouillon n'est stocké.
"""

import sqlite3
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


class CvRunStore:
    def __init__(self, store: Store) -> None:
        self._conn: sqlite3.Connection = store.connection

    def add(self, run: CvRun, now: datetime | None = None) -> None:
        when = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        self._conn.execute(
            "INSERT INTO cv_runs (uid, cv_hash, mode, model, prompt_version, created_at, layout, "
            "achievements, lines_free, trimmed, rejections_first, rejections_final, tokens_in, "
            "tokens_out) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
            ),
        )

    def list_for(self, uid: str) -> list[CvRun]:
        rows = self._conn.execute(
            "SELECT uid, cv_hash, mode, model, prompt_version, layout, achievements, lines_free, "
            "trimmed, rejections_first, rejections_final, tokens_in, tokens_out "
            "FROM cv_runs WHERE uid = ? ORDER BY id",
            (uid,),
        ).fetchall()
        return [CvRun(**dict(row)) for row in rows]

    def count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM cv_runs").fetchone()[0])

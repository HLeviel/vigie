"""Tables de ``match`` dans ``radar.db`` : embeddings (étape 2) ; scores et labels suivent.

Même base et mêmes migrations que ``radar`` (voir ``vigie.match.schema``). Les vecteurs sont des
``float32`` little-endian, de norme 1.
"""

import sqlite3
import struct
from dataclasses import dataclass
from datetime import UTC, datetime

from vigie.radar.store import Store


def encode_vector(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def decode_vector(blob: bytes, dim: int) -> list[float]:
    if len(blob) != 4 * dim:
        raise ValueError("vecteur stocké de taille inattendue")
    return list(struct.unpack(f"<{dim}f", blob))


class EmbeddingStore:
    def __init__(self, store: Store) -> None:
        self._conn: sqlite3.Connection = store.connection

    def get(self, owner: str, model: str, text_hash: str) -> list[float] | None:
        row = self._conn.execute(
            "SELECT dim, vector FROM embeddings WHERE owner = ? AND model = ? AND text_hash = ?",
            (owner, model, text_hash),
        ).fetchone()
        return None if row is None else decode_vector(row["vector"], int(row["dim"]))

    def put(
        self, owner: str, model: str, text_hash: str, vector: list[float], now: datetime
    ) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO embeddings (owner, model, text_hash, dim, vector, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                owner,
                model,
                text_hash,
                len(vector),
                encode_vector(vector),
                now.astimezone(UTC).isoformat(),
            ),
        )

    def count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0])

    def prune_profiles(self, keep_hash: str) -> int:
        """Supprime les embeddings d'anciennes versions du profil ; renvoie leur nombre."""
        cursor = self._conn.execute(
            "DELETE FROM embeddings WHERE owner LIKE 'profile:%' AND owner NOT LIKE ?",
            (f"profile:{keep_hash}:%",),
        )
        return cursor.rowcount


@dataclass(frozen=True)
class ScoringKey:
    """Ce qui rend un score valable : profil, modèle d'embedding et réglage du scoring."""

    profile_hash: str
    model: str  # nom de l'embedder, ex. « local:<modèle> »
    signature: str  # réglage du scoring (voir ``scoring.scoring_signature``)
    min_score: float = 0.0  # seuil d'affichage du digest (ne fait pas partie de la clé stockée)
    stage: str = "hybrid"
    # Clé de l'étage LLM (``stage="llm"``, ``model`` = identifiant OpenRouter, ``signature`` =
    # version du prompt) quand il est activé : le score final en vient s'il existe.
    llm: "ScoringKey | None" = None


class ScoreStore:
    def __init__(self, store: Store) -> None:
        self._conn: sqlite3.Connection = store.connection

    def put(
        self, uid: str, key: ScoringKey, score: float, details_json: str, now: datetime
    ) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO scores (uid, profile_hash, stage, model, prompt_version, "
            "score, details, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid,
                key.profile_hash,
                key.stage,
                key.model,
                key.signature,
                score,
                details_json,
                now.astimezone(UTC).isoformat(),
            ),
        )

    def delete_for(self, uid: str) -> int:
        """Supprime tous les scores d'une offre (hybride et LLM) ; renvoie leur nombre."""
        return self._conn.execute("DELETE FROM scores WHERE uid = ?", (uid,)).rowcount

    def get_many(self, uids: list[str], key: ScoringKey) -> dict[str, tuple[float, str]]:
        """``uid -> (score, details JSON)`` pour les offres déjà scorées avec cette clé."""
        found: dict[str, tuple[float, str]] = {}
        for start in range(0, len(uids), 500):  # limite de variables SQLite
            chunk = uids[start : start + 500]
            marks = ",".join("?" * len(chunk))
            rows = self._conn.execute(
                "SELECT uid, score, details FROM scores "  # noqa: S608 (marqueurs constants)
                f"WHERE profile_hash = ? AND stage = ? AND model = ? AND prompt_version = ? "
                f"AND uid IN ({marks})",
                (key.profile_hash, key.stage, key.model, key.signature, *chunk),
            ).fetchall()
            for row in rows:
                found[str(row["uid"])] = (float(row["score"]), str(row["details"]))
        return found

    def count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0])


LABELS = ("pertinent", "peut-être", "non pertinent")
# Gain utilisé par nDCG ; ``pertinent`` seul compte comme pertinent pour precision@k et recall@k.
LABEL_GAIN = {"pertinent": 2, "peut-être": 1, "non pertinent": 0}


class LabelStore:
    def __init__(self, store: Store) -> None:
        self._conn: sqlite3.Connection = store.connection

    def put(self, uid: str, profile_hash: str, label: str, now: datetime) -> None:
        if label not in LABELS:
            raise ValueError("étiquette inconnue")
        self._conn.execute(
            "INSERT OR REPLACE INTO labels (uid, profile_hash, label, labeled_at) "
            "VALUES (?, ?, ?, ?)",
            (uid, profile_hash, label, now.astimezone(UTC).isoformat()),
        )

    def latest(self) -> dict[str, str]:
        """Dernière étiquette de chaque offre, **quelle que soit la version du profil**.

        Les annotations sont conservées quand le profil évolue : on ne réannote qu'à la demande
        (``vigie match label --relabel``). Une réannotation remplace l'ancienne étiquette.
        """
        rows = self._conn.execute(
            "SELECT uid, label FROM labels ORDER BY labeled_at, profile_hash"
        ).fetchall()
        return {str(r["uid"]): str(r["label"]) for r in rows}  # la dernière ligne l'emporte

    def newest(self) -> str:
        row = self._conn.execute("SELECT MAX(labeled_at) FROM labels").fetchone()
        return str(row[0] or "")

    def count_other_profiles(self, profile_hash: str) -> int:
        """Étiquettes posées sous une autre version du profil (conservées, pour information)."""
        row = self._conn.execute(
            "SELECT COUNT(*) FROM labels WHERE profile_hash != ?", (profile_hash,)
        ).fetchone()
        return int(row[0])


class LlmCallStore:
    """Un enregistrement par appel au juge : jetons seulement, jamais de texte."""

    def __init__(self, store: Store) -> None:
        self._conn: sqlite3.Connection = store.connection

    def add(
        self,
        run_id: str,
        uid: str,
        model: str,
        prompt_version: str,
        prompt_tokens: int,
        completion_tokens: int,
        outcome: str,
        now: datetime,
    ) -> None:
        self._conn.execute(
            "INSERT INTO llm_calls (run_id, uid, model, prompt_version, prompt_tokens, "
            "completion_tokens, outcome, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                uid,
                model,
                prompt_version,
                prompt_tokens,
                completion_tokens,
                outcome,
                now.astimezone(UTC).isoformat(),
            ),
        )

    def totals(self, run_id: str) -> tuple[int, int, int]:
        """(appels, jetons d'entrée, jetons de sortie) d'une exécution."""
        row = self._conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(completion_tokens), 0) "
            "FROM llm_calls WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        return int(row[0]), int(row[1]), int(row[2])


class EmbeddingCallStore:
    """Un enregistrement par appel d'embeddings facturé : textes et jetons seulement."""

    def __init__(self, store: Store, run_id: str = "") -> None:
        self._conn: sqlite3.Connection = store.connection
        self._run_id = run_id

    def record(self, model: str, texts: int, prompt_tokens: int, now: datetime) -> None:
        self._conn.execute(
            "INSERT INTO embedding_calls (run_id, model, texts, prompt_tokens, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (self._run_id, model, texts, prompt_tokens, now.astimezone(UTC).isoformat()),
        )

    def totals(self, run_id: str) -> tuple[int, int, int]:
        """(appels, textes, jetons d'entrée) d'une exécution."""
        row = self._conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(texts), 0), COALESCE(SUM(prompt_tokens), 0) "
            "FROM embedding_calls WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        return int(row[0]), int(row[1]), int(row[2])

"""Migration SQL de la table ``cv_runs`` (section 14 de la spec ``cv``).

Comme ``vigie.match.schema``, ce fichier n'importe rien (évite un cycle avec ``radar.store``).
Aucun texte généré n'est stocké : seulement des compteurs, des identifiants et des empreintes.
"""

CV_RUNS_MIGRATION = """
CREATE TABLE cv_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL,
    cv_hash TEXT NOT NULL,
    mode TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    layout TEXT NOT NULL,
    achievements INTEGER NOT NULL,
    lines_free INTEGER NOT NULL,
    trimmed INTEGER NOT NULL,
    rejections_first INTEGER NOT NULL,
    rejections_final INTEGER NOT NULL,
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL
);
CREATE INDEX idx_cv_runs_uid ON cv_runs (uid);
"""

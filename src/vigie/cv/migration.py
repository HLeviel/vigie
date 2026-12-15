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

# Migration 8 (spec ``cv`` 1.11) : cache de la pertinence par modèle de décision et compteurs de
# pertinence dans ``cv_runs``. Aucun texte n'est stocké.
RELEVANCE_MIGRATION = """
CREATE TABLE relevance (
    uid TEXT NOT NULL,
    item TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    question TEXT NOT NULL,
    questions_version TEXT NOT NULL,
    value REAL NOT NULL,
    confidence REAL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (uid, item, text_hash, model, question, questions_version)
);
ALTER TABLE cv_runs ADD COLUMN relevance_provider TEXT NOT NULL DEFAULT '';
ALTER TABLE cv_runs ADD COLUMN relevance_model TEXT NOT NULL DEFAULT '';
ALTER TABLE cv_runs ADD COLUMN relevance_calls INTEGER NOT NULL DEFAULT 0;
ALTER TABLE cv_runs ADD COLUMN relevance_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE cv_runs ADD COLUMN relevance_cost REAL;
ALTER TABLE cv_runs ADD COLUMN relevance_unanswered INTEGER NOT NULL DEFAULT 0;
"""

# Migration 9 (spec ``cv`` 1.13) : l'empreinte du texte de l'offre envoyé à Jev entre dans la clé du
# cache de pertinence (la table est recréée : c'est un cache) ; ``cv_runs`` garde si l'offre
# disposait d'une description complète fournie.
DESCRIPTIONS_CV_MIGRATION = """
DROP TABLE relevance;
CREATE TABLE relevance (
    uid TEXT NOT NULL,
    offer_hash TEXT NOT NULL,
    item TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    question TEXT NOT NULL,
    questions_version TEXT NOT NULL,
    value REAL NOT NULL,
    confidence REAL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (uid, offer_hash, item, text_hash, model, question, questions_version)
);
ALTER TABLE cv_runs ADD COLUMN offer_description TEXT NOT NULL DEFAULT '';
"""

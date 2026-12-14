"""Aides des tests de `context` et `make` : configuration, base et faux embeddings fictifs."""

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.cv.verify_helpers import EXAMPLE_CV
from tests.match.fakes import FakeEmbedder
from tests.radar.factories import NOW, make_offer
from vigie.match.embedders import base
from vigie.radar.cli import root
from vigie.radar.models import Offer
from vigie.radar.store import Store

runner = CliRunner()
SEARCHES = "searches:\n  - { name: s, keywords: [a], departments: ['69'] }\n"
PROFILE = EXAMPLE_CV.parent / "profile.example.yaml"
CV_RELEVANCE = "cv:\n  relevance:\n    provider: embeddings\n"
OFFER_DESCRIPTION = (
    "Nous recherchons un ingénieur IA pour concevoir un moteur RAG sur AWS avec Python et SQL. "
    "Vous travaillerez avec nos équipes de la santé et de l'industrie. " * 3
)


def offer(**changes: Any) -> Offer:
    data: dict[str, Any] = {
        "source_id": "make-1",
        "title": "Ingénieur IA",
        "company": "Acme Robotics",
        "location_label": "Lyon",
        "description": OFFER_DESCRIPTION,
    }
    return make_offer(**(data | changes))


def prepare_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    cv_extra: str = "",
    relevance_extra: str = "",
    jev: str | None = None,
    offers: list[Offer] | None = None,
) -> dict[str, Any]:
    """Configuration `cv` et `match` fictives, base avec une offre, faux embedder `local`."""
    monkeypatch.delenv("VIGIE_STATE_BUCKET", raising=False)
    monkeypatch.chdir(tmp_path)
    embedder = FakeEmbedder(name="local:fictif")
    monkeypatch.setitem(base.REGISTRY, "local", lambda model, **options: embedder)
    config = tmp_path / "radar.yaml"
    config.write_text(
        SEARCHES
        + f"match:\n  enabled: true\n  profile: {PROFILE}\n"
        + "  embeddings: { provider: local, model: fictif }\n"
        + (
            CV_RELEVANCE
            if jev is None
            else f"cv:\n  relevance:\n    provider: jev\n    model: {jev}\n"
        )
        + relevance_extra
        + f"  enabled: true\n  source: {EXAMPLE_CV}\n"
        + cv_extra,
        encoding="utf-8",
    )
    db = tmp_path / "radar.db"
    stored = offers or [offer()]
    with Store.open(db) as store:
        for item in stored:
            store.insert_offer(item, NOW)
    return {"config": config, "db": db, "dir": tmp_path, "offers": stored, "embedder": embedder}


def invoke(env: dict[str, Any], command: str, *args: str) -> Any:
    argv = ["cv", command, *args, "--config", str(env["config"]), "--db", str(env["db"])]
    return runner.invoke(root, argv)

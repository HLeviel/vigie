"""Alertes Welcome to the Jungle. Motif de lien **non vérifié** (aucun email réel disponible)."""

import re

from vigie.radar.sources.email_alerts.parsing import SenderSpec

SPEC = SenderSpec(
    key="wttj",
    hosts=frozenset({"welcometothejungle.com", "www.welcometothejungle.com"}),
    path_regex=re.compile(r"/(?:fr|en)/companies/(?P<company>[^/?#]+)/jobs/(?P<id>[^/?#]+)"),
)

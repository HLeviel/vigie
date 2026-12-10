"""Alertes LinkedIn. Motif de lien **non vérifié** (aucun email réel disponible)."""

import re

from vigie.radar.sources.email_alerts.parsing import SenderSpec

SPEC = SenderSpec(
    key="linkedin",
    hosts=frozenset({"linkedin.com", "www.linkedin.com"}),
    path_regex=re.compile(r"/(?:comm/)?jobs/view/(?:[^/?#]*-)?(?P<id>\d+)"),
)

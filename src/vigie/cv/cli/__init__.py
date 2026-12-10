"""Interface en ligne de commande ``vigie cv`` : une commande par fonction, regroupées par thème.

Comme pour ``radar`` et ``match``, la sortie n'affiche que des compteurs, des noms de variables et
des positions : jamais le contenu du CV, ni un secret. Point d'entrée : ``vigie.cv.cli:app``.
"""

from vigie.cv.cli.common import app

# L'ordre d'import fixe l'ordre des commandes dans l'aide : check, template, schema, verify,
# render, context, draft, make, lines, full, eval, import (ne pas trier).
# isort: off
from vigie.cv.cli import checking, drafting, layout, evaluation  # noqa: F401
# isort: on

__all__ = ["app"]

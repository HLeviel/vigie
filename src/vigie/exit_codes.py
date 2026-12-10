"""Codes de sortie des commandes ``vigie`` (``radar``, ``match``, ``cv``), définis une seule fois.

``radar run`` utilise 0 à 6, ``match`` reprend 1, 5 et 6, ``cv`` 1, 6 et 7. Priorité de
``radar run`` quand plusieurs échecs coexistent : 5 > 4 > 6 > 3 > 2.
"""

EXIT_OK = 0
EXIT_CONFIG = 1  # configuration, argument ou fichier invalide
EXIT_ALL_FAILED = 2  # toutes les sources ont échoué
EXIT_SOME_FAILED = 3  # au moins une source a échoué
EXIT_DELIVERY = 4  # envoi du digest échoué (les offres restent à notifier)
EXIT_STATE = 5  # état S3 inaccessible ou non synchronisé
EXIT_MATCH = 6  # scoring en échec (le digest part quand même)
EXIT_REJECTIONS = 6  # cv : au moins un rejet du vérificateur ou une substitution (même numéro)
EXIT_TYPST = 7  # cv : composition Typst impossible

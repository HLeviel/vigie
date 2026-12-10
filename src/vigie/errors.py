"""Exceptions à message affichable.

Un échec est consigné sous la forme ``Type: message`` (rapport d'exécution, base). Pour toute
exception, seul le type est affiché ; le message l'est seulement pour une ``SafeMessageError``, dont
le texte est **fixe et sans donnée sensible** (ni critère, ni hôte, ni identifiant, ni texte d'offre
ou de réponse du fournisseur).
"""

from typing import Any, ClassVar


class SafeMessageError(Exception):
    """Base des exceptions dont le message peut être affiché tel quel.

    Toute sous-classe est enregistrée par son nom, sauf si elle déclare ``safe=False`` (message qui
    pourrait un jour porter autre chose qu'un texte fixe).
    """

    _safe_names: ClassVar[set[str]] = set()

    def __init_subclass__(cls, *, safe: bool = True, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if safe:
            SafeMessageError._safe_names.add(cls.__name__)
        else:
            SafeMessageError._safe_names.discard(cls.__name__)


def is_safe_error_name(name: str) -> bool:
    """Le type consigné est-il celui d'une exception dont le message peut être affiché ?"""
    return name in SafeMessageError._safe_names


def safe_error_names() -> frozenset[str]:
    return frozenset(SafeMessageError._safe_names)


def failure_reason(error_message: str | None) -> str:
    """Raison affichable d'un échec : type d'exception, plus le message s'il est sûr."""
    if not error_message:
        return ""
    kind, _, detail = error_message.partition(": ")
    if is_safe_error_name(kind) and detail:
        return f" ({kind} : {detail})"
    return f" ({kind})"

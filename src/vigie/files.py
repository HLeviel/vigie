"""Écriture de fichiers privés (mode 0600), commune à tous les modules.

Les sorties de Vigie (offres retenues, CV, mesures, état S3, étiquettes) sont des données
personnelles : jamais lisibles par un autre utilisateur, jamais écrites à travers un lien
symbolique.
"""

import os
import tempfile
from pathlib import Path

PRIVATE_MODE = 0o600


def _as_bytes(data: bytes | str) -> bytes:
    return data if isinstance(data, bytes) else data.encode("utf-8")


def write_private(path: Path, data: bytes | str, *, exclusive: bool = False) -> None:
    """Écrit ``data`` dans ``path`` en mode 0600, sans suivre un lien symbolique final.

    ``O_NOFOLLOW`` refuse un lien symbolique à la place du fichier ; ``fchmod`` ramène à 0600 un
    fichier déjà présent (qui garderait sinon ses anciens droits). Avec ``exclusive``, un fichier
    existant n'est jamais écrasé (``FileExistsError``, ``O_EXCL``). Le dossier parent est créé.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_EXCL if exclusive else os.O_TRUNC)
    descriptor = os.open(path, flags, PRIVATE_MODE)
    _write_descriptor(descriptor, data)


def _write_descriptor(descriptor: int, data: bytes | str) -> None:
    """Mode 0600 puis écriture ; le descripteur est toujours fermé (jamais fermé deux fois)."""
    try:
        os.fchmod(descriptor, PRIVATE_MODE)
    except BaseException:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(_as_bytes(data))


def replace_private(path: Path, data: bytes | str) -> None:
    """Remplace ``path`` de façon atomique (fichier temporaire du même dossier, mode 0600).

    Le fichier temporaire est supprimé si l'écriture échoue : jamais de demi-fichier à la place de
    l'ancien, jamais de reste dans le dossier.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".vigie-", suffix=".tmp")
    try:
        _write_descriptor(descriptor, data)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise

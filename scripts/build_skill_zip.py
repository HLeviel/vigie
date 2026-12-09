"""Construit l'archive de la Skill ``vigie-cv`` (release.yml) : ``vigie-cv/`` à la racine.

Fichiers triés, dates et droits fixes : deux constructions du même dossier donnent la même archive.
"""

import sys
import zipfile
from pathlib import Path

SKILL = Path("skills/vigie-cv")
_DATE = (2020, 1, 1, 0, 0, 0)


def build(skill: Path, target: Path) -> int:
    """Écrit l'archive ; renvoie le nombre de fichiers. ``SKILL.md`` est obligatoire."""
    if not (skill / "SKILL.md").is_file():
        raise FileNotFoundError(f"SKILL.md absent de {skill}")
    files = sorted(p for p in skill.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            info = zipfile.ZipInfo(f"{skill.name}/{path.relative_to(skill).as_posix()}", _DATE)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
    return len(files)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage : build_skill_zip.py <archive.zip>", file=sys.stderr)
        return 2
    try:
        count = build(SKILL, Path(argv[1]))
    except (OSError, FileNotFoundError) as exc:
        print(f"archive de la Skill impossible : {exc}", file=sys.stderr)
        return 1
    print(f"{argv[1]} : {count} fichier(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

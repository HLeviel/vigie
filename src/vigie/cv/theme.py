"""Thème du gabarit livré (niveau 1, section 8 de la spec ``cv``) : réglages et polices.

Le thème et ``fonts_dir`` arrivent de la configuration (``cv.theme``, ``cv.fonts_dir``). Ils sont
passés au gabarit dans les données JSON, jamais par concaténation. Le réglage actif est un état de
module que la CLI fixe une fois par commande (``configure``) : le rendu, la mesure et la clé du
cache de mesure le lisent. Sans réglage, le thème par défaut reproduit exactement le gabarit livré.
"""

import hashlib
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typst
from pydantic import BaseModel, ConfigDict, Field, field_validator

SECTION_KEYS = (
    "experience",
    "career",
    "skills",
    "education",
    "certifications",
    "languages",
    "achievements",
    "key",
    "others",
    "activities",
)
_FONT_EXTENSIONS = {".ttf", ".otf"}
Hex = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]


class ThemeError(Exception):
    """Thème ou polices invalides. Le message ne contient aucune donnée du CV."""


CONTRACT_VERSION = "1"
_CONTRACT_DECLARATION = re.compile(
    r'^[ \t]*#let[ \t]+vigie-template-contract[ \t]*=[ \t]*"([^"\n]*)"', re.MULTILINE
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Margins(_Strict):
    x: float = Field(default=18, ge=10, le=30)
    y: float = Field(default=14, ge=8, le=30)


class Spacing(_Strict):
    block_pt: float = Field(default=8, ge=0, le=30)
    part_pt: float = Field(default=5.5, ge=0, le=30)
    section_above_pt: float = Field(default=9, ge=0, le=30)
    section_below_pt: float = Field(default=4, ge=0, le=30)


class SectionTitles(_Strict):
    fr: dict[str, str] = Field(default_factory=dict)
    en: dict[str, str] = Field(default_factory=dict)

    @field_validator("fr", "en")
    @classmethod
    def _known_keys(cls, titles: dict[str, str]) -> dict[str, str]:
        unknown = sorted(set(titles) - set(SECTION_KEYS))
        if unknown:
            raise ValueError("titre de section inconnu : " + ", ".join(unknown))
        if any(not value.strip() for value in titles.values()):
            raise ValueError("un libellé ne peut pas être vide")
        return {key: " ".join(value.split()) for key, value in titles.items()}


class CvTheme(_Strict):
    font: str = Field(default="Libertinus Serif", min_length=1)
    heading_font: str | None = Field(default=None, min_length=1)
    size_pt: float = Field(default=10, ge=9, le=11)
    accent: Hex = "#000000"  # titres de section et filets ; noir : rendu du gabarit livré
    margins_mm: Margins = Field(default_factory=Margins)
    spacing: Spacing = Field(default_factory=Spacing)
    section_titles: SectionTitles = Field(default_factory=SectionTitles)


@dataclass(frozen=True)
class RenderSettings:
    theme: CvTheme
    fonts_dir: Path | None = None
    template: Path | None = None  # gabarit complet du CV (niveau 2) ; None : gabarit livré
    letter_template: Path | None = None  # gabarit complet de la lettre ; None : gabarit livré


_current: ContextVar[RenderSettings] = ContextVar("vigie_cv_render_settings")
_DEFAULT = RenderSettings(CvTheme())


def current() -> RenderSettings:
    return _current.get(_DEFAULT)


def font_paths(settings: RenderSettings | None = None) -> list[Path]:
    fonts_dir = (settings or current()).fonts_dir
    return [fonts_dir] if fonts_dir is not None else []


def available_families(fonts_dir: Path | None) -> set[str]:
    """Polices utilisables : celles de Typst et de ``fonts_dir`` (jamais celles du système)."""
    paths = [str(fonts_dir)] if fonts_dir is not None else []
    return set(typst.Fonts(include_system_fonts=False, font_paths=paths).families())


def check_contract(path: Path, option: str) -> None:
    """Refuse un gabarit absent, illisible ou qui ne déclare pas la version 1 du contrat."""
    if path.suffix != ".typ" or not path.is_file():
        raise ThemeError(f"{option} : fichier .typ introuvable")
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise ThemeError(f"{option} : fichier illisible (UTF-8 attendu)") from None
    found = _CONTRACT_DECLARATION.search(source)
    if found is None:
        raise ThemeError(
            f'{option} : déclaration absente ; ajouter `#let vigie-template-contract = "'
            f'{CONTRACT_VERSION}"` (contrat attendu : {CONTRACT_VERSION})'
        )
    if found.group(1) != CONTRACT_VERSION:
        raise ThemeError(
            f"{option} : contrat {found.group(1)!r} non pris en charge ; "
            f"contrat attendu : {CONTRACT_VERSION!r}"
        )


def check_template_folder(template: Path | None, option: str, protected: dict[str, Path]) -> None:
    """Refuse un gabarit dont le dossier contient un fichier protégé.

    Typst lit tout fichier sous le dossier du gabarit (la racine) : si ce dossier contenait la
    configuration ou ``cv.source``, un gabarit pourrait les lire. ``protected`` : libellé -> chemin.
    """
    if template is None:
        return
    folder = template.resolve().parent
    for label, path in protected.items():
        if path.resolve().is_relative_to(folder):
            raise ThemeError(
                f"{option} : le dossier du gabarit contient {label} ; utiliser un dossier dédié "
                "aux gabarits (par exemple templates/)"
            )


def validate(
    theme: CvTheme,
    fonts_dir: Path | None,
    template: Path | None = None,
    letter_template: Path | None = None,
) -> RenderSettings:
    """Refuse un dossier de polices absent, une police introuvable et un gabarit qui ne respecte
    pas le contrat (pas de repli silencieux sur le gabarit livré)."""
    if template is not None:
        check_contract(template, "cv.template")
    if letter_template is not None:
        check_contract(letter_template, "cv.letter_template")
    if fonts_dir is not None and not fonts_dir.is_dir():
        raise ThemeError("cv.fonts_dir : dossier introuvable")
    families = available_families(fonts_dir)
    for name in (theme.font, theme.heading_font):
        if name is not None and name not in families:
            raise ThemeError(
                f"police introuvable : {name} ; livrées par Typst : "
                f"{', '.join(sorted(available_families(None)))}, ou ajouter le fichier "
                "à cv.fonts_dir"
            )
    return RenderSettings(theme, fonts_dir, template, letter_template)


def configure(
    theme: CvTheme,
    fonts_dir: Path | None,
    template: Path | None = None,
    letter_template: Path | None = None,
) -> None:
    """Fixe le réglage actif (vérifié) ; ``ThemeError`` si une police ou un gabarit est refusé."""
    _current.set(validate(theme, fonts_dir, template, letter_template))


@contextmanager
def using(settings: RenderSettings) -> Iterator[None]:
    """Réglage actif le temps d'un bloc (tests)."""
    token = _current.set(settings)
    try:
        yield
    finally:
        _current.reset(token)


def fonts_fingerprint(fonts_dir: Path | None) -> str:
    digest = hashlib.sha256()
    if fonts_dir is not None:
        for path in sorted(fonts_dir.rglob("*")):
            if path.suffix.lower() in _FONT_EXTENSIONS and path.is_file():
                digest.update(path.relative_to(fonts_dir).as_posix().encode())
                digest.update(path.read_bytes())
    return digest.hexdigest()


def fingerprint(template: bytes, settings: RenderSettings | None = None) -> str:
    """Empreinte du gabarit, du thème et des polices : clé du cache de mesure (section 8)."""
    settings = settings or current()
    digest = hashlib.sha256(template)
    digest.update(settings.theme.model_dump_json().encode())
    digest.update(fonts_fingerprint(settings.fonts_dir).encode())
    return digest.hexdigest()[:12]

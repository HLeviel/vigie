"""Éléments Markdown communs au CV (``draft_render``) et à la lettre (``letter``)."""

import re


def escape(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", text)


def markdown_contact(item: dict[str, str | None]) -> str:
    """Élément d'en-tête : texte seul, ou lien court dont la cible est l'URL complète."""
    text = escape(item["text"] or "")
    if item["url"] is None:
        return text
    target = re.sub(r"[ ()<>]", lambda m: f"%{ord(m.group()):02X}", item["url"])
    return f"[{text}]({target})"

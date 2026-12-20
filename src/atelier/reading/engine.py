"""Moteur de lecture : applique un paramétrage à une page poussée stockée.

Le MÊME moteur sert au test d'un paramétrage (outil MCP) et au service d'analyse :
c'est ce qui garantit qu'un test donne exactement le résultat d'une vraie analyse.
Il ne contacte jamais le site d'achat et n'exécute jamais un script de la page : les
scripts ne sont lus que comme du texte, pour y trouver du JSON.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

import soupsieve as sv
from bs4 import BeautifulSoup, Tag

from atelier.candidates.capture_payload import CaptureDetails, parse_capture_details
from atelier.pages.reading import PageImage
from atelier.reading.schema import ReadingConfig, Rule, SizesRule

# Un motif s'applique au plus à ce nombre de caractères : borne le coût d'un motif
# mal écrit sur un script de plusieurs Mo.
MAX_MATCH_INPUT = 200_000
# Texte source gardé pour l'IA : au-delà, il est tronqué (pas refusé) ; c'est une
# matière première, pas une valeur affichée.
MAX_SOURCE_TEXT = 20_000


@dataclass
class ReadingResult:
    landmarks_ok: bool
    missing_landmarks: list[str]
    raw: dict[str, Any] = field(default_factory=dict)  # valeurs lues, avant validation
    details: CaptureDetails | None = None  # valeurs validées (mêmes règles que la capture)
    photo_positions: list[int] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    source_text: str | None = None

    def as_dict(self) -> dict[str, Any]:
        details = self.details
        return {
            "landmarks_ok": self.landmarks_ok,
            "missing_landmarks": self.missing_landmarks,
            "fields": {} if details is None else {
                "title": details.title, "description": details.description,
                "composition": details.composition,
                "price": None if details.purchase_price is None else str(details.purchase_price),
                "currency": details.currency, "shop_name": details.shop_name,
                "site_item_id": details.site_item_id,
                "sizes": [s.as_json() for s in details.sizes],
                "source_text": self.source_text,
            },
            "photo_positions": self.photo_positions,
            "missing_fields": self.missing_fields,
            "ignored": [] if details is None else [
                {"field": i.field, "reason": i.reason} for i in details.ignored
            ],
            "errors": self.errors,
        }  # fmt: skip


class _Page:
    """Document analysé une fois, et JSON des scripts mis en cache."""

    def __init__(self, html: str) -> None:
        self.soup = BeautifulSoup(html, "html.parser")
        self._json: dict[tuple[str, str | None], Any] = {}

    def script_json(self, selector: str, pattern: str | None) -> Any:
        key = (selector, pattern)
        if key not in self._json:
            self._json[key] = None
            for script in sv.select(selector, self.soup):
                text = script.string or script.get_text() or ""
                if pattern:
                    found = re.search(pattern, text[:MAX_MATCH_INPUT], re.DOTALL)
                    if not found:
                        continue
                    text = found.group(1) if found.groups() else found.group(0)
                try:
                    self._json[key] = json.loads(text)
                    break
                except json.JSONDecodeError:
                    continue
        return self._json[key]


def _walk(data: Any, path: str | None) -> Any:
    if path is None:
        return data
    for key in path.split("."):
        if isinstance(data, dict):
            data = data.get(key)
        elif isinstance(data, list) and key.lstrip("-").isdigit():
            index = int(key)
            data = data[index] if -len(data) <= index < len(data) else None
        else:
            return None
        if data is None:
            return None
    return data


def _text_of(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Tag):
        return " ".join(value.get_text(" ").split()) or None
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip() or None


def _apply_pattern(value: str | None, pattern: str | None) -> str | None:
    if value is None or pattern is None:
        return value
    found = re.search(pattern, value[:MAX_MATCH_INPUT], re.DOTALL)
    if not found:
        return None
    return (found.group(1) if found.groups() else found.group(0)).strip() or None


def _resolve(page: _Page, rule: Rule, context: Any) -> Any:
    """Valeur BRUTE désignée par une règle (élément, objet JSON ou texte)."""
    if rule.json_script:
        return _walk(page.script_json(rule.json_script, rule.json_pattern), rule.path)
    if isinstance(context, (dict, list)) and not rule.selector:
        return _walk(context, rule.path)  # règle relative à un objet JSON
    scope = context if isinstance(context, Tag) else page.soup
    element = sv.select_one(rule.selector, scope) if rule.selector else scope
    if element is None:
        return None
    if rule.attribute:
        attr = element.get(rule.attribute)
        return " ".join(attr) if isinstance(attr, list) else attr
    return element


def _read(page: _Page, rule: Rule, context: Any = None) -> str | None:
    return _apply_pattern(_text_of(_resolve(page, rule, context)), rule.pattern)


def _items(page: _Page, rule: Rule) -> list[Any]:
    if rule.json_script:
        found = _walk(page.script_json(rule.json_script, rule.json_pattern), rule.path)
        return found if isinstance(found, list) else []
    return list(sv.select(rule.selector, page.soup)) if rule.selector else []


def _sizes(page: _Page, rule: SizesRule) -> list[dict[str, Any]]:
    sizes = []
    for item in _items(page, rule.items):
        label = _read(page, rule.label, item)
        if label is None:
            continue
        available: bool | None = None
        if rule.available is not None:
            flag = _read(page, rule.available, item)
            if flag is not None:
                pattern = rule.available_pattern or r"^(true|1|yes|oui)$"
                available = re.search(pattern, flag, re.IGNORECASE) is not None
        ships = _read(page, rule.ships_from, item) if rule.ships_from else None
        sizes.append({"label": label, "available": available, "ships_from": ships})
    return sizes


def _best_src(img: Tag, base: str) -> str | None:
    # Même choix que l'extension à l'envoi : plus grand descripteur de srcset, sinon src.
    srcset = img.get("srcset")
    if isinstance(srcset, str) and srcset.strip():
        candidates = []
        for part in srcset.split(","):
            bits = part.strip().split()
            if bits:
                size = bits[1] if len(bits) > 1 else "1"
                try:
                    weight = float(size.rstrip("wx") or 1)
                except ValueError:
                    weight = 1.0
                candidates.append((weight, bits[0]))
        if candidates:
            return urljoin(base, max(candidates)[1])
    src = img.get("src")
    return urljoin(base, src) if isinstance(src, str) and src else None


def _photos(page: _Page, config: ReadingConfig, url: str, images: list[PageImage]) -> list[int]:
    if config.images is None:
        return []
    wanted: set[str] = set()
    if config.images.selector:
        for img in sv.select(config.images.selector, page.soup):
            src = _best_src(img, url) if img.name == "img" else None
            if src:
                wanted.add(src)
    kept = []
    for image in images:
        by_selector = image.source_url in wanted
        by_pattern = (
            bool(config.images.url_pattern)
            and re.search(config.images.url_pattern or "", image.source_url) is not None
        )
        # Les deux critères, s'ils sont donnés, doivent être satisfaits ensemble.
        if config.images.selector and config.images.url_pattern:
            keep = by_selector and by_pattern
        else:
            keep = by_selector or by_pattern
        if keep:
            kept.append(image.position)
    return kept


def apply_config(
    config: ReadingConfig, html: str, url: str, images: list[PageImage]
) -> ReadingResult:
    page = _Page(html)
    missing_landmarks = []
    for landmark in config.landmarks:
        element = sv.select_one(landmark.selector, page.soup)
        text = " ".join(element.get_text(" ").split()) if element is not None else ""
        if element is None or (
            landmark.text_pattern and not re.search(landmark.text_pattern, text)
        ):
            missing_landmarks.append(landmark.selector)
    if missing_landmarks:
        # Repères absents : la page a « bougé » ; rien n'est lu (décision de Gael).
        return ReadingResult(False, missing_landmarks)
    result = ReadingResult(True, [])
    for name, rule in config.fields.items():
        try:
            result.raw[name] = _read(page, rule)
        except (re.error, ValueError, TypeError) as exc:
            # Un champ illisible ne fait jamais tomber la lecture : il sera « manquant ».
            result.raw[name] = None
            result.errors.append(f"{name} : {exc}")
    if config.sizes is not None:
        result.raw["sizes"] = _sizes(page, config.sizes)
    result.photo_positions = _photos(page, config, url, images)
    source = result.raw.get("source_text")
    result.source_text = source[:MAX_SOURCE_TEXT] if isinstance(source, str) else None
    # Le texte source n'est pas un champ de capture : il n'entre pas dans la validation.
    present = {k: v for k, v in result.raw.items() if v not in (None, []) and k != "source_text"}
    # Mêmes règles de validation que la capture enrichie (prix, devise, longueurs).
    result.details = parse_capture_details({"url": url, **present})
    expected = [*config.fields, *(["sizes"] if config.sizes else [])]
    ignored = {i.field for i in result.details.ignored}
    result.missing_fields = [
        n for n in expected
        if (n == "source_text" and not result.source_text)
        or (n != "source_text" and (n not in present or n in ignored))
    ]  # fmt: skip
    if config.images is not None and not result.photo_positions:
        result.missing_fields.append("photos")
    return result

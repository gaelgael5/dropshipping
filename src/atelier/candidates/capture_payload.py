"""Lecture de ce que l'extension envoie avec l'URL : chaque champ est facultatif.

Repli VOLONTAIRE : un champ présent mais mal formé (devise inconnue, prix non
numérique, titre trop long) est écarté et signalé, il ne fait PAS échouer la
capture. L'extension lit des pages qui changent sans prévenir ; perdre l'article
pour un champ illisible serait pire que de le recevoir incomplet. La valeur
d'origine reste dans les données brutes. Les limites sont celles de la fiche
(fields.py), pour que chaque valeur enregistrée y reste éditable.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from atelier.candidates.fields import FieldValueError, parse_currency, parse_price

MAX_SIZES = 50
MAX_SIZE_LABEL = 20  # même borne que les tailles saisies dans la fiche
MAX_MISSING_FIELDS = 50


class CaptureRequestError(ValueError):
    """Le corps ne permet pas de capturer : URL absente ou corps illisible."""


@dataclass(frozen=True)
class SizeOffer:
    label: str
    available: bool | None
    ships_from: str | None

    def as_json(self) -> dict[str, Any]:
        return {"label": self.label, "available": self.available, "ships_from": self.ships_from}


@dataclass(frozen=True)
class IgnoredField:
    field: str
    reason: str


@dataclass
class CaptureDetails:
    url: str
    title: str | None = None
    description: str | None = None
    composition: str | None = None
    purchase_price: Decimal | None = None
    currency: str | None = None
    sizes: list[SizeOffer] = field(default_factory=list)
    shop_name: str | None = None
    site_item_id: str | None = None
    missing_fields: list[str] = field(default_factory=list)
    extension_version: str | None = None
    adapter_name: str | None = None
    adapter_version: str | None = None
    raw: Any = None
    ignored: list[IgnoredField] = field(default_factory=list)

    @property
    def available_sizes(self) -> list[str]:
        # Seules les tailles DITES disponibles : une disponibilité inconnue n'est
        # pas un « oui » (aucune valeur déduite, comme dans la fiche).
        return list(dict.fromkeys(s.label for s in self.sizes if s.available is True))

    def saved_fields(self) -> list[str]:
        """Champs d'article effectivement enregistrés, dans l'ordre du contrat."""
        names = ["title", "description", "composition", "shop_name", "site_item_id"]
        saved = [n for n in names if getattr(self, n) is not None]
        if self.purchase_price is not None:
            saved.append("price")
        if self.currency is not None:
            saved.append("currency")
        if self.sizes:
            saved.append("sizes")
        return saved


def _text(max_len: int) -> Callable[[Any], str | None]:
    def parse(value: Any) -> str | None:
        if not isinstance(value, str):
            raise FieldValueError("Texte attendu.")
        clean = value.strip()
        if len(clean) > max_len:
            raise FieldValueError(f"{max_len} caractères maximum.")
        return clean or None

    return parse


def _price(value: Any) -> Decimal | None:
    # bool est un int en Python : True deviendrait un prix de 1.
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise FieldValueError("Prix attendu sous forme de nombre, ex. 12.50.")
    return parse_price(str(value))  # type: ignore[return-value]


def _currency(value: Any) -> str | None:
    if not isinstance(value, str):
        raise FieldValueError("Devise attendue en code ISO à 3 lettres, ex. EUR.")
    return parse_currency(value)  # type: ignore[return-value]


def _sizes(value: Any) -> list[SizeOffer]:
    if not isinstance(value, list) or len(value) > MAX_SIZES:
        raise FieldValueError(f"Liste de {MAX_SIZES} tailles au plus attendue.")
    offers: list[SizeOffer] = []
    for item in value:
        if not isinstance(item, dict):
            raise FieldValueError('Chaque taille est un objet {"label": ...}.')
        label = _text(MAX_SIZE_LABEL)(item.get("label"))
        available = item.get("available")
        if label is None or not (available is None or isinstance(available, bool)):
            raise FieldValueError("Taille sans libellé, ou disponibilité non booléenne.")
        ships_from = item.get("ships_from")
        offers.append(
            SizeOffer(label, available, None if ships_from is None else _text(50)(ships_from))
        )
    return offers


def _missing(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_MISSING_FIELDS:
        raise FieldValueError(f"Liste de {MAX_MISSING_FIELDS} noms de champs au plus attendue.")
    names = [_text(50)(v) for v in value]
    return [n for n in names if n]


_PARSERS: dict[str, tuple[str, Callable[[Any], Any]]] = {
    "title": ("title", _text(200)),
    "description": ("description", _text(5000)),
    "composition": ("composition", _text(1000)),
    "price": ("purchase_price", _price),
    "currency": ("currency", _currency),
    "sizes": ("sizes", _sizes),
    "shop_name": ("shop_name", _text(200)),
    "site_item_id": ("site_item_id", _text(100)),
    "missing_fields": ("missing_fields", _missing),
    "extension_version": ("extension_version", _text(50)),
    "adapter_name": ("adapter_name", _text(50)),
    "adapter_version": ("adapter_version", _text(50)),
}


# Champs facultatifs acceptés : liste publiée dans contracts/capture.openapi.json.
CAPTURE_FIELDS = frozenset(_PARSERS)


def parse_capture_details(body: Any) -> CaptureDetails:
    """Lit le corps JSON d'une capture ; seule une URL absente le rend inutilisable."""
    if not isinstance(body, dict) or not isinstance(body.get("url"), str):
        raise CaptureRequestError('corps attendu : {"url": "https://...", ...}')
    details = CaptureDetails(url=body["url"], raw=body.get("raw"))
    for key, value in body.items():
        if key in ("url", "raw") or value is None:
            continue
        if key not in _PARSERS:
            # Champ inconnu signalé plutôt que refusé : une extension plus récente
            # que le serveur doit pouvoir capturer quand même.
            details.ignored.append(IgnoredField(key, "champ inconnu de cette version"))
            continue
        attribute, parse = _PARSERS[key]
        try:
            setattr(details, attribute, parse(value))
        except FieldValueError as exc:
            details.ignored.append(IgnoredField(key, str(exc)))
    return details

from __future__ import annotations

from decimal import Decimal

import pytest

from atelier.candidates.capture_payload import CaptureRequestError, parse_capture_details

URL = "https://shein.com/a-p-1.html"


def test_parse_url_only_has_no_field_and_nothing_ignored() -> None:
    details = parse_capture_details({"url": URL})
    assert details.saved_fields() == [] and details.ignored == []


@pytest.mark.parametrize("body", [None, [], {}, {"url": 12}, {"title": "x"}])
def test_parse_without_url_string_is_refused(body: object) -> None:
    with pytest.raises(CaptureRequestError):
        parse_capture_details(body)


def test_parse_full_body_maps_every_field() -> None:
    details = parse_capture_details({
        "url": URL, "title": " Robe ", "description": "Longue", "composition": "100 % coton",
        "price": "12.5", "currency": "eur", "shop_name": "Boutique X", "site_item_id": "sw123",
        "sizes": [{"label": "S", "available": True, "ships_from": "FR"},
                  {"label": "M", "available": False}, {"label": "L"}],
        "missing_fields": ["composition"], "extension_version": "0.1.0",
        "adapter_name": "shein", "adapter_version": "3", "raw": {"any": ["thing"]},
    })  # fmt: skip
    assert details.title == "Robe" and details.currency == "EUR"
    assert details.purchase_price == Decimal("12.5")
    # Seule la taille dite disponible ; « inconnue » (L) n'est pas un oui.
    assert details.available_sizes == ["S"]
    assert details.raw == {"any": ["thing"]} and details.ignored == []
    assert details.saved_fields() == [
        "title", "description", "composition", "shop_name", "site_item_id",
        "price", "currency", "sizes",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("price", "douze"),
        ("price", -3),
        ("price", True),
        ("currency", "EURO"),
        ("title", "x" * 201),
        ("title", 42),
        ("sizes", "S,M"),
        ("sizes", [{"label": "S", "available": "oui"}]),
        ("missing_fields", "title"),
    ],
)
def test_parse_malformed_field_is_ignored_not_fatal(key: str, value: object) -> None:
    details = parse_capture_details({"url": URL, key: value, "description": "gardée"})
    assert [i.field for i in details.ignored] == [key]
    assert details.description == "gardée"


def test_parse_unknown_field_is_reported_not_refused() -> None:
    details = parse_capture_details({"url": URL, "rating": 4.5})
    assert details.ignored[0].field == "rating"
    assert "inconnu" in details.ignored[0].reason


def test_parse_null_fields_are_simply_absent() -> None:
    details = parse_capture_details({"url": URL, "title": None, "price": None})
    assert details.ignored == [] and details.saved_fields() == []

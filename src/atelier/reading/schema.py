"""Format du paramétrage de lecture : déclaratif, sans aucun code exécutable.

Un agent l'écrit après avoir lu des pages poussées. Il dit :
- les REPÈRES qui prouvent que la page a la structure attendue (sinon : page modifiée) ;
- où lire chaque champ de l'article (sélecteur CSS, attribut ou texte, chemin dans un
  JSON contenu dans un script de la page, expression régulière) ;
- quelles images de la page sont les photos de l'article.
Interdit (ticket) : tout code exécutable. Seuls des sélecteurs, chemins et motifs.
"""

from __future__ import annotations

import re
from typing import Literal

import soupsieve as sv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Bornes : un paramétrage vient d'un agent, un motif démesuré pourrait bloquer l'analyse.
MAX_PATTERN = 300
MAX_SELECTOR = 500

FieldName = Literal[
    "title", "description", "composition", "price", "currency", "shop_name", "site_item_id",
    # Texte du site (description, caractéristiques) gardé comme SOURCE de la candidate :
    # il nourrit la complétion par l'IA et ne remplace jamais la description master.
    "source_text",
]  # fmt: skip


def _check_selector(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > MAX_SELECTOR:
        raise ValueError(f"sélecteur trop long ({MAX_SELECTOR} caractères au plus)")
    try:
        sv.compile(value)
    except sv.SelectorSyntaxError as exc:
        raise ValueError(f"sélecteur CSS invalide « {value} » : {exc}") from None
    return value


def _check_pattern(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > MAX_PATTERN:
        raise ValueError(f"motif trop long ({MAX_PATTERN} caractères au plus)")
    try:
        re.compile(value)
    except re.error as exc:
        raise ValueError(f"expression régulière invalide « {value} » : {exc}") from None
    return value


_PATH_RE = re.compile(r"^[A-Za-z0-9_$@-]+(\.[A-Za-z0-9_$@-]+)*$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rule(_Strict):
    """Où lire une valeur. Source : un élément (selector) OU un JSON de script (json_script).

    - selector + attribute : valeur d'un attribut ; sans attribute : texte de l'élément.
      Dans une règle relative (tailles), un selector absent désigne l'élément courant.
    - json_script : sélecteur du <script> qui contient le JSON ; json_pattern : motif
      dont le groupe 1 isole le JSON dans le texte du script (sinon : tout le texte) ;
      path : chemin dans le JSON, clés et indices séparés par des points (a.b.0.c).
    - pattern : motif appliqué à la valeur obtenue ; le groupe 1 s'il existe.
    """

    selector: str | None = None
    attribute: str | None = Field(default=None, max_length=100)
    json_script: str | None = None
    json_pattern: str | None = None
    path: str | None = Field(default=None, max_length=300)
    pattern: str | None = None

    _sel = field_validator("selector", "json_script")(_check_selector)
    _pat = field_validator("json_pattern", "pattern")(_check_pattern)

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str | None) -> str | None:
        if value is not None and not _PATH_RE.fullmatch(value):
            raise ValueError(f"chemin JSON invalide « {value} » : clés séparées par des points")
        return value

    @model_validator(mode="after")
    def _one_source(self) -> Rule:
        if self.selector and self.json_script:
            raise ValueError(
                "une règle lit SOIT un élément (selector), SOIT un script (json_script)"
            )
        if self.json_pattern and not self.json_script:
            raise ValueError("json_pattern n'a de sens qu'avec json_script")
        return self


class SizesRule(_Strict):
    """Les tailles : une liste d'éléments (ou d'objets JSON), lus un à un.

    items désigne la liste ; label, available et ships_from se lisent RELATIVEMENT à
    chaque élément (selector relatif, ou path relatif pour un objet JSON).
    available_pattern : si la valeur lue correspond au motif, la taille est disponible ;
    sinon elle ne l'est pas. Sans valeur lue : disponibilité inconnue.
    """

    items: Rule
    label: Rule
    available: Rule | None = None
    available_pattern: str | None = None
    ships_from: Rule | None = None

    _pat = field_validator("available_pattern")(_check_pattern)


class Landmark(_Strict):
    selector: str
    text_pattern: str | None = None

    _sel = field_validator("selector")(_check_selector)
    _pat = field_validator("text_pattern")(_check_pattern)


class ImagesRule(_Strict):
    """Photos de l'article parmi les images poussées : images désignées par un sélecteur
    (balises <img>), et/ou dont l'adresse d'origine correspond à un motif."""

    selector: str | None = None
    url_pattern: str | None = None

    _sel = field_validator("selector")(_check_selector)
    _pat = field_validator("url_pattern")(_check_pattern)

    @model_validator(mode="after")
    def _at_least_one(self) -> ImagesRule:
        if not self.selector and not self.url_pattern:
            raise ValueError("images : selector ou url_pattern attendu")
        return self


class ReadingConfig(_Strict):
    landmarks: list[Landmark] = Field(min_length=1, max_length=20)
    fields: dict[FieldName, Rule] = Field(default_factory=dict)
    sizes: SizesRule | None = None
    images: ImagesRule | None = None

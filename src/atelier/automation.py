"""Automatisation des étapes ou mode pas à pas (demande de Gael, 23 décembre 2026).

Étapes d'un article : lecture de la page → complétion de la fiche par l'IA → photo
portée. Chaque étape après la lecture peut s'enchaîner seule (case cochée) ou attendre
le clic de Gael (pas à pas). Une ligne unique en base, valeurs par défaut posées par la
migration 0028 : complétion automatique (comportement d'avant), photo à la main.
"""

from __future__ import annotations

from dataclasses import dataclass

from atelier.candidates.repository import _Conn


@dataclass(frozen=True)
class Automation:
    auto_completion: bool
    auto_photo: bool


async def db_get_automation(conn: _Conn) -> Automation:
    row = await conn.fetchrow(
        "SELECT auto_completion, auto_photo FROM automation_settings WHERE id = 1"
    )
    if row is None:  # la migration pose la ligne : son absence est une panne
        raise RuntimeError("réglage d'automatisation absent (migration 0028)")
    return Automation(row["auto_completion"], row["auto_photo"])


async def db_set_automation(conn: _Conn, settings: Automation) -> None:
    await conn.execute(
        "UPDATE automation_settings SET auto_completion = $1, auto_photo = $2,"
        " updated_at = now() WHERE id = 1",
        settings.auto_completion, settings.auto_photo,
    )  # fmt: skip

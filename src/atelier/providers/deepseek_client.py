"""Client DeepSeek : API au format OpenAI (chat/completions), texte seulement en sortie.

Écart volontaire par rapport à OpenAI : pas de génération d'image (DeepSeek n'en
propose pas), et le contrôle d'un modèle passe par la LISTE des modèles, l'API ne
documentant pas de fiche par modèle.
"""

from __future__ import annotations

from atelier.providers.base import ImageInput
from atelier.providers.errors import ErrorKind, ProviderError
from atelier.providers.openai_client import OpenAIClient


class DeepSeekClient(OpenAIClient):
    base_url = "https://api.deepseek.com"

    async def check_model(self, model: str) -> None:
        data = await self._request("GET", "/models")
        known = {m.get("id") for m in data.get("data") or [] if isinstance(m, dict)}
        if model not in known:
            raise ProviderError(
                self.config.name, ErrorKind.REQUEST,
                f"modèle inconnu ; disponibles : {', '.join(sorted(k for k in known if k))}",
            )  # fmt: skip

    async def edit_image(self, prompt: str, images: list[ImageInput]) -> bytes:
        raise ProviderError(self.config.name, ErrorKind.REQUEST, "DeepSeek ne génère pas d'images")

    async def generate_image(self, prompt: str) -> bytes:
        raise ProviderError(self.config.name, ErrorKind.REQUEST, "DeepSeek ne génère pas d'images")

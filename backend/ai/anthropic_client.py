"""
ai/anthropic_client.py — Le vrai client IA (API Claude d'Anthropic).

Il respecte l'interface DraftClient (ai/draft.py) : une seule méthode
complete(system, user) -> str. Le reste du code ne sait donc pas s'il parle
au vrai client ou au faux client des tests.

- La clé API est fournie par l'appelant (qui la lit dans ANTHROPIC_API_KEY,
  côté serveur) : elle n'est jamais écrite dans le code (CLAUDE.md, règle 3).
- Le paquet "anthropic" n'est importé qu'à la création du client
  (import paresseux) : l'application et les tests fonctionnent sans lui.
- Les tests injectent un faux SDK (paramètre sdk_client) : aucun appel réseau.
"""
import os
from typing import Optional

# Modèle utilisé : variable d'environnement, sinon valeur par défaut.
# (Nom propre à l'application, pour ne pas entrer en conflit avec
# d'autres outils qui lisent leurs propres variables.)
MODEL_ENV_VAR = "SQLDESIGNER_AI_MODEL"
DEFAULT_MODEL = "claude-haiku-5-5"  # le moins cher ; comparaison avec Sonnet prévue au module G

# Plafond de la réponse (en jetons) et délai maximal d'un appel (en secondes).
# Le SDK réessaie déjà de lui-même les pannes réseau (2 fois par défaut).
DEFAULT_MAX_TOKENS = 8_000
DEFAULT_TIMEOUT_SECONDS = 120.0

# Repli côté serveur (documentation officielle, "Server-side fallback", bêta) :
# si un filtre de sécurité refuse la demande, l'API la relance sur un autre
# modèle dans le même appel. Uniquement pour les modèles qui le prennent en charge.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = frozenset({
    "claude-fable-5-2", "claude-mythos-5-2",
    "claude-fable-5-1", "claude-mythos-5-1",
    "claude-fable-5",
    "claude-opus-5-5", "claude-opus-5",
    "claude-sonnet-5-5",
})


class AIClientError(Exception):
    """La réponse de l'API n'est pas utilisable (refus, réponse coupée, vide)."""


def configured_model() -> str:
    """Le modèle choisi par la variable d'environnement, ou le modèle par défaut."""
    return os.getenv(MODEL_ENV_VAR, "").strip() or DEFAULT_MODEL


class AnthropicDraftClient:
    """Client IA réel : envoie le prompt système et la demande à l'API Claude."""

    def __init__(
        self,
        api_key: str,
        model: Optional[str] = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        sdk_client=None,
    ):
        self.model = model or configured_model()
        self.max_tokens = max_tokens
        self.timeout = timeout

        if sdk_client is None:
            import anthropic  # import paresseux : ImportError si le paquet est absent

            sdk_client = anthropic.Anthropic(api_key=api_key, timeout=timeout)
        self._sdk = sdk_client

    @property
    def uses_fallback(self) -> bool:
        return self.model in FALLBACK_MODELS

    def complete(self, system: str, user: str) -> str:
        request = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if self.uses_fallback:
            response = self._sdk.beta.messages.create(
                **request, fallbacks="default", betas=[FALLBACK_BETA]
            )
        else:
            response = self._sdk.messages.create(**request)

        # Toujours regarder POURQUOI la réponse s'est arrêtée avant de la lire.
        if response.stop_reason == "refusal":
            raise AIClientError("The model declined the request.")
        if response.stop_reason == "max_tokens":
            raise AIClientError(f"The response was cut off at {self.max_tokens} tokens.")

        # La réponse est une liste de blocs (texte, réflexion, repli…) : on garde le texte.
        text = "".join(block.text for block in response.content if block.type == "text")
        if not text.strip():
            raise AIClientError("The model returned no text.")
        return text

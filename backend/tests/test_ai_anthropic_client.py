"""
test_ai_anthropic_client.py — Le vrai client IA, testé avec un FAUX SDK.

Aucun appel réseau : le SDK Anthropic est remplacé par un objet qui note
les requêtes et renvoie une réponse préparée. Le paquet "anthropic" n'a
même pas besoin d'être installé.
"""
import json
import sys
from types import SimpleNamespace

import pytest

from ai.anthropic_client import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_MODEL,
    FALLBACK_BETA,
    MODEL_ENV_VAR,
    AIClientError,
    AnthropicDraftClient,
)
from ai.draft import DraftError, SchemaDraft, generate_draft


def block(type_, text=""):
    return SimpleNamespace(type=type_, text=text)


def response(*blocks, stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks))


class FakeMessages:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


class FakeSDK:
    """Imite anthropic.Anthropic : .messages.create et .beta.messages.create."""

    def __init__(self, reply):
        self.messages = FakeMessages(reply)
        self.beta = SimpleNamespace(messages=FakeMessages(reply))


@pytest.fixture(autouse=True)
def no_model_override(monkeypatch):
    """Chaque test part sans variable de modèle (même si elle existe sur la machine)."""
    monkeypatch.delenv(MODEL_ENV_VAR, raising=False)


# --- Modèle, plafond, délai ------------------------------------------------------

def test_default_model_and_limits():
    client = AnthropicDraftClient(api_key="x", sdk_client=FakeSDK(response(block("text", "ok"))))
    assert client.model == DEFAULT_MODEL == "claude-haiku-5-5"
    assert client.max_tokens == DEFAULT_MAX_TOKENS == 8_000
    assert client.timeout == 120.0
    assert client.uses_fallback is False   # Haiku 5.5 n'est pas dans la liste du repli


def test_model_comes_from_environment(monkeypatch):
    monkeypatch.setenv(MODEL_ENV_VAR, "  claude-sonnet-5-5  ")
    client = AnthropicDraftClient(api_key="x", sdk_client=FakeSDK(response(block("text", "ok"))))
    assert client.model == "claude-sonnet-5-5"


def test_explicit_model_wins_over_environment(monkeypatch):
    monkeypatch.setenv(MODEL_ENV_VAR, "claude-sonnet-5-5")
    client = AnthropicDraftClient(api_key="x", model="claude-opus-5-5",
                                  sdk_client=FakeSDK(response(block("text", "ok"))))
    assert client.model == "claude-opus-5-5"


# --- Requête envoyée ---------------------------------------------------------------

def test_request_uses_fallback_on_supported_model():
    sdk = FakeSDK(response(block("text", "ok")))
    AnthropicDraftClient(api_key="x", model="claude-opus-5-5",
                         sdk_client=sdk).complete(system="consignes", user="demande")

    assert sdk.messages.calls == []            # passe par l'API bêta
    (call,) = sdk.beta.messages.calls
    assert call == {
        "model": "claude-opus-5-5",
        "max_tokens": DEFAULT_MAX_TOKENS,
        "system": "consignes",
        "messages": [{"role": "user", "content": "demande"}],
        "fallbacks": "default",
        "betas": [FALLBACK_BETA],
    }


def test_request_without_fallback_on_other_model():
    sdk = FakeSDK(response(block("text", "ok")))
    AnthropicDraftClient(api_key="x", max_tokens=500,      # modèle par défaut : Haiku 5.5
                         sdk_client=sdk).complete(system="s", user="u")

    assert sdk.beta.messages.calls == []
    (call,) = sdk.messages.calls
    assert call["model"] == "claude-haiku-5-5"
    assert call["max_tokens"] == 500
    assert "fallbacks" not in call and "betas" not in call


# --- Lecture de la réponse ---------------------------------------------------------

def test_text_blocks_are_joined_and_other_blocks_ignored():
    reply = response(block("thinking"), block("fallback"), block("text", '{"a": '), block("text", "1}"))
    client = AnthropicDraftClient(api_key="x", sdk_client=FakeSDK(reply))
    assert client.complete("s", "u") == '{"a": 1}'


@pytest.mark.parametrize(
    "reply, message",
    [
        (response(stop_reason="refusal"), "declined"),
        (response(block("text", '{"name": "x'), stop_reason="max_tokens"), "cut off"),
        (response(block("text", "   ")), "no text"),
        (response(block("thinking")), "no text"),
    ],
)
def test_unusable_responses_raise(reply, message):
    client = AnthropicDraftClient(api_key="x", sdk_client=FakeSDK(reply))
    with pytest.raises(AIClientError, match=message):
        client.complete("s", "u")


# --- Import paresseux ----------------------------------------------------------------

def test_missing_anthropic_package_raises_import_error(monkeypatch):
    """Sans faux SDK, le client importe "anthropic" ; s'il manque : ImportError."""
    monkeypatch.setitem(sys.modules, "anthropic", None)  # simule un paquet absent
    with pytest.raises(ImportError):
        AnthropicDraftClient(api_key="x")


# --- Intégration avec le reste du pipeline -------------------------------------------

def test_works_as_draft_client_with_generate_draft():
    draft = {"name": "Notes", "tables": [
        {"name": "note", "fields": [{"name": "id", "type": "INT", "is_primary_key": True}]}]}
    sdk = FakeSDK(response(block("text", json.dumps(draft))))

    result = generate_draft("Une base de notes", AnthropicDraftClient(api_key="x", sdk_client=sdk))

    assert isinstance(result, SchemaDraft)
    assert sdk.messages.calls[0]["system"].startswith("You design relational database schemas.")


def test_refusal_becomes_draft_error_in_pipeline():
    sdk = FakeSDK(response(stop_reason="refusal"))
    with pytest.raises(DraftError, match="AI client failed: The model declined"):
        generate_draft("Une base de notes", AnthropicDraftClient(api_key="x", sdk_client=sdk))

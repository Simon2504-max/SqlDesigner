"""
test_ai_routes.py — Route POST /ai/schema-draft (routers/ai.py).

Aucun appel réseau :
  - ANTHROPIC_API_KEY est supprimée pour CHAQUE test de ce fichier (même si
    elle existe sur ta machine), donc le vrai client ne peut jamais être créé ;
  - le client IA est remplacé par un faux client via app.dependency_overrides.
"""
import json
import logging
import sys

import pytest

import models
from database import SessionLocal
from main import app
from routers.ai import AI_SERVICE_ERROR, AI_UNAVAILABLE, GENERATION_FAILED, get_draft_client

URL = "/ai/schema-draft"
# Texte facile à repérer : il ne doit JAMAIS apparaître dans le journal
DESCRIPTION = "Une bibliothèque ZORGLUB_SECRET_42 avec des auteurs et des livres"

VALID_DRAFT = {
    "name": "Bibliothèque",
    "tables": [
        {"name": "auteur", "fields": [
            {"name": "id", "type": "SERIAL", "is_primary_key": True},
            {"name": "nom", "type": "VARCHAR", "length": 100},
        ]},
        {"name": "livre", "fields": [
            {"name": "id", "type": "SERIAL", "is_primary_key": True},
            {"name": "auteur_id", "type": "INTEGER"},
        ]},
    ],
    "relations": [
        {"from_table": "auteur", "from_field": "id", "to_table": "livre", "to_field": "auteur_id", "type": "OM"},
    ],
}
VALID = json.dumps(VALID_DRAFT)


class ScriptedClient:
    """Faux client IA : une réponse (texte) ou une exception par appel, dans l'ordre."""

    def __init__(self, *script):
        self._script = iter(script)
        self.calls = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append({"system": system, "user": user})
        try:
            step = next(self._script)
        except StopIteration:
            pytest.fail(f"ScriptedClient called {len(self.calls)} times, more than scripted.")
        if isinstance(step, BaseException):
            raise step
        return step


@pytest.fixture(autouse=True)
def no_real_api_key(monkeypatch):
    """Protection réseau : aucune vraie clé pendant ces tests."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def use_client():
    """Installe un faux client à la place de get_draft_client, puis le retire après le test."""
    def install(fake):
        app.dependency_overrides[get_draft_client] = lambda: fake
        return fake

    yield install
    app.dependency_overrides.pop(get_draft_client, None)


@pytest.fixture
def ai_logs(caplog):
    caplog.set_level(logging.INFO, logger="routers.ai")
    return caplog


def count_rows() -> dict:
    """Compte directement en base, sans passer par l'API."""
    with SessionLocal() as db:
        return {
            "schemas": db.query(models.Schema).count(),
            "tables": db.query(models.Table).count(),
            "fields": db.query(models.Field).count(),
            "relations": db.query(models.Relation).count(),
        }


NOTHING = {"schemas": 0, "tables": 0, "fields": 0, "relations": 0}


# ---------------------------------------------------------------------------
# 401 : authentification obligatoire
# ---------------------------------------------------------------------------

def test_requires_authentication(client, use_client):
    fake = use_client(ScriptedClient())

    response = client.post(URL, json={"description": DESCRIPTION})

    assert response.status_code == 401
    assert fake.calls == []


def test_401_takes_priority_over_503(client):
    """Sans connexion ET sans clé : 401, pas 503 (l'utilisateur est vérifié en premier)."""
    response = client.post(URL, json={"description": DESCRIPTION})
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# 503 : fonction indisponible
# ---------------------------------------------------------------------------

def test_missing_api_key_gives_503(client, alice, ai_logs):
    response = client.post(URL, json={"description": DESCRIPTION}, headers=alice)

    assert response.status_code == 503
    assert response.json() == {"detail": AI_UNAVAILABLE}
    assert "ANTHROPIC_API_KEY is not set" in ai_logs.text


def test_missing_anthropic_package_gives_503(client, alice, ai_logs, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-for-test")
    monkeypatch.setitem(sys.modules, "anthropic", None)  # simule un paquet absent : aucun réseau

    response = client.post(URL, json={"description": DESCRIPTION}, headers=alice)

    assert response.status_code == 503
    assert response.json() == {"detail": AI_UNAVAILABLE}
    assert "'anthropic' package is not installed" in ai_logs.text
    assert "fake-key-for-test" not in ai_logs.text   # la clé n'est jamais journalisée


# ---------------------------------------------------------------------------
# 200 : succès, sans écriture en base
# ---------------------------------------------------------------------------

def test_success_returns_verified_draft_and_writes_nothing(client, alice, use_client, ai_logs):
    fake = use_client(ScriptedClient(VALID))

    response = client.post(URL, json={"description": f"  {DESCRIPTION}  "}, headers=alice)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["draft"]["name"] == "Bibliothèque"
    assert body["tables"] == ["auteur", "livre"]
    assert 'CREATE TABLE "auteur"' in body["sql"]
    assert body["attempts"] == 1
    assert set(body) == {"draft", "sql", "warnings", "tables", "attempts"}  # pas d'historique d'erreurs
    assert fake.calls[0]["user"] == DESCRIPTION                             # espaces retirés

    # Rien n'est écrit en base (CLAUDE.md, règle 1)
    assert client.get("/schemas/", headers=alice).json() == []
    assert count_rows() == NOTHING
    assert "ZORGLUB_SECRET_42" not in ai_logs.text


# ---------------------------------------------------------------------------
# 422 : l'IA n'a pas produit de brouillon valide
# ---------------------------------------------------------------------------

def test_generation_failure_gives_generic_422(client, alice, use_client, ai_logs):
    use_client(ScriptedClient("pas du JSON", "toujours pas", "encore raté"))

    response = client.post(URL, json={"description": DESCRIPTION}, headers=alice)

    assert response.status_code == 422
    assert response.json() == {"detail": GENERATION_FAILED}     # aucun détail interne
    assert "after 3 attempts" in ai_logs.text                   # le détail est dans le journal
    assert "not valid JSON" in ai_logs.text
    assert "ZORGLUB_SECRET_42" not in ai_logs.text              # jamais la description
    assert count_rows() == NOTHING


# ---------------------------------------------------------------------------
# 502 : panne du service IA
# ---------------------------------------------------------------------------

def test_client_failure_gives_generic_502(client, alice, use_client, ai_logs):
    fake = use_client(ScriptedClient(RuntimeError("connection refused")))

    response = client.post(URL, json={"description": DESCRIPTION}, headers=alice)

    assert response.status_code == 502
    assert response.json() == {"detail": AI_SERVICE_ERROR}
    assert "connection refused" not in response.text
    assert "connection refused" in ai_logs.text
    assert "ZORGLUB_SECRET_42" not in ai_logs.text
    assert len(fake.calls) == 1                                 # pas de nouvel essai


# ---------------------------------------------------------------------------
# 422 : description refusée AVANT tout appel à l'IA
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("description", ["a" * 2001, "   ", ""])
def test_invalid_description_is_rejected_without_calling_ai(client, alice, use_client, description):
    fake = use_client(ScriptedClient(VALID))

    response = client.post(URL, json={"description": description}, headers=alice)

    assert response.status_code == 422
    assert fake.calls == []


def test_unknown_body_field_is_rejected(client, alice, use_client):
    fake = use_client(ScriptedClient(VALID))

    response = client.post(URL, json={"description": DESCRIPTION, "owner": 999}, headers=alice)

    assert response.status_code == 422
    assert fake.calls == []

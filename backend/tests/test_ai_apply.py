"""
test_ai_apply.py — Route POST /ai/schema-draft/apply (routers/ai.py).

Le brouillon confirmé est revalidé, revérifié, puis créé en UNE transaction.
Aucun appel réseau : cette route n'utilise pas le client IA, et la clé est
de toute façon supprimée pour chaque test.
"""
import copy
import logging
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

import models
from database import SessionLocal
from routers import ai as ai_router
from routers.ai import INVALID_DRAFT, SAVE_FAILED

URL = "/ai/schema-draft/apply"
# Message du gestionnaire IntegrityError de main.py (doublon)
DUPLICATE_MESSAGE = "This name already exists here (duplicate)."

DRAFT = {
    "name": "Bibliothèque",
    "tables": [
        {"name": "auteur", "fields": [
            {"name": "id", "type": "SERIAL", "is_primary_key": True},
            {"name": "nom", "type": "VARCHAR", "length": 100, "is_nullable": False},
        ]},
        {"name": "livre", "fields": [
            {"name": "id", "type": "SERIAL", "is_primary_key": True},
            {"name": "titre", "type": "VARCHAR", "default_value": "l'auteur"},
            {"name": "auteur_id", "type": "INTEGER"},
        ]},
    ],
    "relations": [
        {"from_table": "auteur", "from_field": "id", "to_table": "livre", "to_field": "auteur_id", "type": "OM"},
    ],
}

NOTHING = {"schemas": 0, "tables": 0, "fields": 0, "relations": 0}


def draft(**changes) -> dict:
    data = copy.deepcopy(DRAFT)
    data.update(changes)
    return data


def count_rows() -> dict:
    """Compte directement en base, sans passer par l'API."""
    with SessionLocal() as db:
        return {
            "schemas": db.query(models.Schema).count(),
            "tables": db.query(models.Table).count(),
            "fields": db.query(models.Field).count(),
            "relations": db.query(models.Relation).count(),
        }


@pytest.fixture(autouse=True)
def no_real_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def ai_logs(caplog):
    caplog.set_level(logging.INFO, logger="routers.ai")
    return caplog


# ---------------------------------------------------------------------------
# 401
# ---------------------------------------------------------------------------

def test_requires_authentication(client):
    response = client.post(URL, json=draft())
    assert response.status_code == 401
    assert count_rows() == NOTHING


# ---------------------------------------------------------------------------
# Brouillon valide
# ---------------------------------------------------------------------------

def test_valid_draft_is_created(client, alice):
    response = client.post(URL, json=draft(), headers=alice)

    assert response.status_code == 201, response.text
    created = response.json()
    assert set(created) == {"id", "owner", "name"}           # SchemaRead
    assert created["name"] == "Bibliothèque"
    assert count_rows() == {"schemas": 1, "tables": 2, "fields": 5, "relations": 1}

    with SessionLocal() as db:
        schema = db.get(models.Schema, uuid.UUID(created["id"]))
        assert sorted(t.name for t in schema.tables) == ["auteur", "livre"]
        livre = next(t for t in schema.tables if t.name == "livre")
        assert [(f.name, f.position) for f in livre.fields] == [("id", 0), ("titre", 1), ("auteur_id", 2)]
        assert livre.fields[0].is_primary_key and not livre.fields[0].is_nullable
        assert livre.fields[1].default_value == "l'auteur"
        relation = db.query(models.Relation).one()
        assert (relation.field_from.parent_table.name, relation.field_from.name) == ("auteur", "id")
        assert (relation.field_to.parent_table.name, relation.field_to.name) == ("livre", "auteur_id")
        assert relation.type == "OM"

    # Le schéma créé fonctionne avec l'export SQL existant
    sql = client.get(f"/schemas/{created['id']}/sql", headers=alice).json()["sql"]
    assert 'FOREIGN KEY ("auteur_id") REFERENCES "auteur" ("id")' in sql
    assert [s["name"] for s in client.get("/schemas/", headers=alice).json()] == ["Bibliothèque"]


def test_draft_without_relations_keeps_all_tables_and_fields(client, alice):
    """Régression : sans relation, les tables et champs doivent quand même être enregistrés."""
    response = client.post(URL, json=draft(relations=[]), headers=alice)

    assert response.status_code == 201, response.text
    assert count_rows() == {"schemas": 1, "tables": 2, "fields": 5, "relations": 0}


# ---------------------------------------------------------------------------
# Brouillon invalide : 422 générique, rien d'écrit
# ---------------------------------------------------------------------------

def _unknown_type():
    data = draft()
    data["tables"][0]["fields"][1]["type"] = "STRING"
    return data


@pytest.mark.parametrize(
    "payload",
    [_unknown_type(), draft(name="Biblio\nATTACH DATABASE 'evil.db' AS evil; --"), draft(owner=999)],
    ids=["unknown type", "name with newline", "owner key added"],
)
def test_invalid_draft_gives_generic_422(client, alice, ai_logs, payload):
    response = client.post(URL, json=payload, headers=alice)

    assert response.status_code == 422
    assert response.json() == {"detail": INVALID_DRAFT}
    assert count_rows() == NOTHING
    assert "invalid draft" in ai_logs.text


def test_draft_refused_by_sqlite_verification(client, alice, ai_logs):
    """Valide pour Pydantic, refusé par SQLite : prouve que la revérification a lieu côté serveur."""
    data = draft()
    data["tables"][1]["fields"].append({"name": "cree_le", "type": "TIMESTAMP", "default_value": "NOW()"})

    response = client.post(URL, json=data, headers=alice)

    assert response.status_code == 422
    assert response.json() == {"detail": INVALID_DRAFT}
    assert "syntax error" not in response.text
    assert "syntax error" in ai_logs.text
    assert count_rows() == NOTHING


# ---------------------------------------------------------------------------
# Échec en cours de création : rollback complet
# ---------------------------------------------------------------------------

def test_failure_after_flush_rolls_everything_back(client, alice, ai_logs, monkeypatch):
    seen_inside_transaction = {}

    def broken_add_relations(db, draft, fields_by_name):
        # À ce moment, le flush a déjà écrit schéma, tables et champs DANS la transaction.
        seen_inside_transaction["tables"] = db.query(models.Table).count()
        seen_inside_transaction["fields"] = db.query(models.Field).count()
        raise RuntimeError("disk full")

    monkeypatch.setattr(ai_router, "_add_relations", broken_add_relations)

    response = client.post(URL, json=draft(), headers=alice)

    assert seen_inside_transaction == {"tables": 2, "fields": 5}  # le flush avait bien écrit
    assert response.status_code == 500
    assert response.json() == {"detail": SAVE_FAILED}
    assert "disk full" not in response.text
    assert "disk full" in ai_logs.text
    assert count_rows() == NOTHING                                  # tout a été annulé


def test_integrity_error_is_rolled_back_and_handled_by_main_handler(client, alice, monkeypatch):
    def violating_add_relations(db, draft, fields_by_name):
        raise IntegrityError("INSERT ...", {}, Exception("UNIQUE constraint failed: relations"))

    monkeypatch.setattr(ai_router, "_add_relations", violating_add_relations)

    response = client.post(URL, json=draft(), headers=alice)

    assert response.status_code == 409
    assert response.json() == {"detail": DUPLICATE_MESSAGE}   # message du gestionnaire de main.py
    assert count_rows() == NOTHING


# ---------------------------------------------------------------------------
# Même nom : permis, comme POST /schemas/
# ---------------------------------------------------------------------------

def test_same_name_twice_for_same_owner_is_allowed(client, alice):
    first = client.post(URL, json=draft(), headers=alice)
    second = client.post(URL, json=draft(), headers=alice)

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json()["id"] != second.json()["id"]
    assert count_rows() == {"schemas": 2, "tables": 4, "fields": 10, "relations": 2}


def test_same_name_is_allowed_for_another_owner(client, alice, bob):
    assert client.post(URL, json=draft(), headers=alice).status_code == 201
    assert client.post(URL, json=draft(), headers=bob).status_code == 201


# ---------------------------------------------------------------------------
# Isolation : un autre utilisateur ne voit rien
# ---------------------------------------------------------------------------

def test_other_user_sees_nothing(client, alice, bob):
    schema_id = client.post(URL, json=draft(), headers=alice).json()["id"]

    assert client.get("/schemas/", headers=bob).json() == []
    assert client.get(f"/schemas/{schema_id}", headers=bob).status_code == 404
    assert client.get(f"/schemas/{schema_id}/sql", headers=bob).status_code == 404

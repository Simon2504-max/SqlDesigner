"""
test_ai_draft.py — Validation des brouillons de schéma (ai/draft.py).

Aucun appel réseau ici : on construit les brouillons à la main,
comme si l'IA les avait renvoyés.
"""
import pytest
from pydantic import ValidationError

from ai.draft import MAX_TABLES, FieldDraft, SchemaDraft


def valid_draft() -> dict:
    """Un brouillon correct : des auteurs et leurs livres."""
    return {
        "name": "Bibliothèque",
        "tables": [
            {
                "name": "auteur",
                "fields": [
                    {"name": "id", "type": "serial", "is_primary_key": True},
                    {"name": "nom", "type": "VARCHAR", "length": 100, "is_nullable": False},
                ],
            },
            {
                "name": "livre",
                "fields": [
                    {"name": "id", "type": "SERIAL", "is_primary_key": True},
                    {"name": "titre", "type": "VARCHAR"},
                    {"name": "auteur_id", "type": "INTEGER"},
                ],
            },
        ],
        "relations": [
            {
                "from_table": "auteur", "from_field": "id",
                "to_table": "livre", "to_field": "auteur_id",
                "type": "om",
            }
        ],
    }


def test_valid_draft_is_accepted():
    draft = SchemaDraft.model_validate(valid_draft())

    assert [t.name for t in draft.tables] == ["auteur", "livre"]
    assert draft.tables[0].fields[0].type == "SERIAL"   # normalisé en majuscules
    assert draft.relations[0].type == "OM"


def test_relations_are_optional():
    data = valid_draft()
    del data["relations"]
    assert SchemaDraft.model_validate(data).relations == []


def test_primary_key_is_forced_not_null():
    field = FieldDraft(name="id", type="INT", is_primary_key=True, is_nullable=True)
    assert field.is_nullable is False


def test_unknown_sql_type_is_rejected():
    data = valid_draft()
    data["tables"][0]["fields"][1]["type"] = "STRING"
    with pytest.raises(ValidationError, match="Unknown SQL type"):
        SchemaDraft.model_validate(data)


def test_invalid_identifier_is_rejected():
    data = valid_draft()
    data["tables"][1]["name"] = "mes livres"   # espace interdit
    with pytest.raises(ValidationError):
        SchemaDraft.model_validate(data)


def test_unknown_key_is_rejected():
    data = valid_draft()
    data["tables"][0]["fields"][0]["foreign_key"] = "x"
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        SchemaDraft.model_validate(data)


def test_duplicate_table_is_rejected():
    data = valid_draft()
    data["tables"][1]["name"] = "Auteur"   # même nom, casse différente
    with pytest.raises(ValidationError, match="Duplicate table"):
        SchemaDraft.model_validate(data)


def test_duplicate_field_is_rejected():
    data = valid_draft()
    data["tables"][1]["fields"][1]["name"] = "ID"
    with pytest.raises(ValidationError, match="Duplicate field"):
        SchemaDraft.model_validate(data)


def test_table_without_field_is_rejected():
    data = valid_draft()
    data["tables"][0]["fields"] = []
    with pytest.raises(ValidationError):
        SchemaDraft.model_validate(data)


def test_relation_to_unknown_table_is_rejected():
    data = valid_draft()
    data["relations"][0]["to_table"] = "emprunt"
    with pytest.raises(ValidationError, match="unknown table"):
        SchemaDraft.model_validate(data)


def test_relation_to_unknown_field_is_rejected():
    data = valid_draft()
    data["relations"][0]["to_field"] = "writer_id"
    with pytest.raises(ValidationError, match="unknown field"):
        SchemaDraft.model_validate(data)


def test_self_relation_is_rejected():
    data = valid_draft()
    data["relations"][0].update(to_table="auteur", to_field="id")
    with pytest.raises(ValidationError, match="two different fields"):
        SchemaDraft.model_validate(data)


def test_too_many_tables_is_rejected():
    data = valid_draft()
    data["tables"] = [
        {"name": f"t{i}", "fields": [{"name": "id", "type": "INT"}]}
        for i in range(MAX_TABLES + 1)
    ]
    data["relations"] = []
    with pytest.raises(ValidationError):
        SchemaDraft.model_validate(data)


def test_draft_can_be_read_from_json():
    """C'est sous cette forme (texte JSON) que l'IA renverra le brouillon."""
    text = SchemaDraft.model_validate(valid_draft()).model_dump_json()
    assert SchemaDraft.model_validate_json(text).name == "Bibliothèque"

"""
test_ai_draft.py — Validation des brouillons de schéma (ai/draft.py).

Aucun appel réseau ici : on construit les brouillons à la main,
comme si l'IA les avait renvoyés.
"""
import json  # étape B2

import pytest
from pydantic import ValidationError

from ai.draft import MAX_TABLES, FieldDraft, SchemaDraft
from ai.draft import MAX_DESCRIPTION_LENGTH, DraftError, generate_draft  # étape B2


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


# ---------------------------------------------------------------------------
# Étape B2 : generate_draft avec un faux client (aucun appel réseau)
# ---------------------------------------------------------------------------

class FakeClient:
    """Imite le client IA : renvoie une réponse prévue à l'avance, ou lève une erreur.

    Chaque appel est noté dans self.calls, pour vérifier s'il a eu lieu et avec quoi.
    """

    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append({"system": system, "user": user})
        if self.error is not None:
            raise self.error
        return self.response


def valid_json() -> str:
    return SchemaDraft.model_validate(valid_draft()).model_dump_json()


def test_generate_draft_returns_valid_draft():
    client = FakeClient(response=valid_json())

    draft = generate_draft("  Une bibliothèque avec des auteurs et des livres.  ", client)

    assert isinstance(draft, SchemaDraft)
    assert [t.name for t in draft.tables] == ["auteur", "livre"]
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["user"] == "Une bibliothèque avec des auteurs et des livres."
    assert '"SchemaDraft"' in call["system"]    # le JSON Schema est dans le prompt
    assert "VARCHAR" in call["system"]          # la liste des types aussi


@pytest.mark.parametrize("fence", ["```json", "```JSON", "```"])
def test_code_fences_are_removed(fence):
    client = FakeClient(response=f"{fence}\n{valid_json()}\n```\n")
    assert generate_draft("Une bibliothèque", client).name == "Bibliothèque"


def test_non_json_response_raises_draft_error():
    client = FakeClient(response="Voici votre schéma : une table auteur…")
    with pytest.raises(DraftError, match="not valid JSON"):
        generate_draft("Une bibliothèque", client)


def test_invalid_draft_raises_draft_error_with_details():
    data = valid_draft()
    data["tables"][0]["fields"][1]["type"] = "STRING"
    client = FakeClient(response=json.dumps(data))

    with pytest.raises(DraftError, match=r"tables\.0\.fields\.1\.type") as exc_info:
        generate_draft("Une bibliothèque", client)
    assert isinstance(exc_info.value.__cause__, ValidationError)


@pytest.mark.parametrize("description", ["", "   \n  ", None])
def test_empty_description_does_not_call_client(description):
    client = FakeClient(response=valid_json())
    with pytest.raises(DraftError, match="empty"):
        generate_draft(description, client)
    assert client.calls == []


def test_too_long_description_does_not_call_client():
    client = FakeClient(response=valid_json())
    with pytest.raises(DraftError, match="too long"):
        generate_draft("a" * (MAX_DESCRIPTION_LENGTH + 1), client)
    assert client.calls == []


def test_description_at_max_length_is_accepted():
    client = FakeClient(response=valid_json())
    generate_draft("a" * MAX_DESCRIPTION_LENGTH, client)
    assert len(client.calls) == 1


def test_client_exception_becomes_draft_error():
    original = RuntimeError("connection refused")
    client = FakeClient(error=original)

    with pytest.raises(DraftError, match="AI client failed: connection refused") as exc_info:
        generate_draft("Une bibliothèque", client)
    assert exc_info.value.__cause__ is original


def test_non_text_response_raises_draft_error():
    client = FakeClient(response=None)
    with pytest.raises(DraftError, match="did not return text"):
        generate_draft("Une bibliothèque", client)


def test_description_never_appears_in_system_prompt():
    """Le texte de l'utilisateur va dans le message "user", jamais dans les consignes."""
    description = "Bibliothèque ZORGLUB_7f3a avec des auteurs"  # texte facile à repérer
    client = FakeClient(response=valid_json())

    generate_draft(description, client)

    call = client.calls[0]
    assert call["user"] == description
    assert "ZORGLUB_7f3a" not in call["system"]


@pytest.mark.parametrize("response", ["[]", "null", "42", '"un schéma"'])
def test_valid_json_of_wrong_shape_raises_draft_error(response):
    """Du JSON correct, mais pas un objet : ce n'est pas un brouillon."""
    client = FakeClient(response=response)

    with pytest.raises(DraftError, match="The AI draft is invalid") as exc_info:
        generate_draft("Une bibliothèque", client)
    assert isinstance(exc_info.value.__cause__, ValidationError)


# ---------------------------------------------------------------------------
# Étape C1 : nom du brouillon sans caractère de contrôle, règle NOW() dans le prompt
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_char", ["\n", "\r", "\t", "\x00", "\u2028", "\u202e"])
def test_schema_name_with_control_character_is_rejected(bad_char):
    data = valid_draft()
    data["name"] = f"Biblio{bad_char}thèque"
    with pytest.raises(ValidationError, match="line breaks or control characters"):
        SchemaDraft.model_validate(data)


def test_schema_name_with_accents_and_spaces_is_accepted():
    data = valid_draft()
    data["name"] = "Bibliothèque municipale d'Évry"
    assert SchemaDraft.model_validate(data).name == "Bibliothèque municipale d'Évry"


def test_malicious_schema_name_from_ai_raises_draft_error():
    """Cas malveillant : l'IA glisse une instruction SQL après un retour à la ligne."""
    data = valid_draft()
    data["name"] = "Biblio\nATTACH DATABASE 'evil.db' AS evil; --"
    client = FakeClient(response=json.dumps(data))

    with pytest.raises(DraftError, match="line breaks or control characters"):
        generate_draft("Une bibliothèque", client)


def test_system_prompt_asks_for_current_timestamp_instead_of_now():
    client = FakeClient(response=valid_json())
    generate_draft("Une bibliothèque", client)

    system = client.calls[0]["system"]
    assert "CURRENT_TIMESTAMP" in system
    assert "never NOW()" in system


def test_system_prompt_asks_for_english_snake_case_singular_names():
    client = FakeClient(response=valid_json())
    generate_draft("Une bibliothèque avec des livres et des auteurs", client)

    system = client.calls[0]["system"]
    assert "ALWAYS write the schema name, table names and field names in English" in system
    assert "translate" in system
    assert "snake_case" in system
    assert "Table names are singular" in system

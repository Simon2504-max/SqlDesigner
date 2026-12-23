"""
test_ai_loop.py — Boucle d'auto-correction (ai/loop.py).

Aucun appel réseau : un faux client "scénarisé" renvoie, dans l'ordre,
les réponses prévues par chaque test.
"""
import json

import pytest

from ai.draft import DraftError
from ai.loop import (
    MAX_ALLOWED_ATTEMPTS,
    MAX_FEEDBACK_CHARS,
    DraftGenerationError,
    VerifiedDraft,
    build_retry_message,
    generate_verified_draft,
)

DESCRIPTION = "Une bibliothèque ZORGLUB_42 avec des auteurs et des livres"


class ScriptedClient:
    """Faux client qui suit un scénario : une réponse (texte) ou une exception par appel.

    S'il est appelé plus souvent que prévu, le test échoue immédiatement.
    """

    def __init__(self, *script):
        self._script = iter(script)   # iter() : on parcourt le scénario pas à pas
        self.calls = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append({"system": system, "user": user})
        try:
            step = next(self._script)  # next() : l'étape suivante du scénario
        except StopIteration:
            # pytest.fail n'est PAS une Exception ordinaire : call_client ne peut pas
            # la transformer en DraftError, le test échoue donc clairement.
            pytest.fail(f"ScriptedClient called {len(self.calls)} times, more than scripted.")
        if isinstance(step, BaseException):
            raise step
        return step


def draft_data() -> dict:
    return {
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
            {"from_table": "auteur", "from_field": "id",
             "to_table": "livre", "to_field": "auteur_id", "type": "OM"},
        ],
    }


VALID = json.dumps(draft_data())
NOT_JSON = "Voici votre schéma : une table auteur et une table livre."


def with_now_default() -> str:
    """JSON valide pour Pydantic, mais refusé par SQLite (DEFAULT NOW())."""
    data = draft_data()
    data["tables"][1]["fields"].append({"name": "cree_le", "type": "TIMESTAMP", "default_value": "NOW()"})
    return json.dumps(data)


# ---------------------------------------------------------------------------
# 1. Réussite du premier coup
# ---------------------------------------------------------------------------

def test_success_on_first_attempt():
    client = ScriptedClient(VALID)

    result = generate_verified_draft(DESCRIPTION, client)

    assert isinstance(result, VerifiedDraft)
    assert result.attempts == 1
    assert result.errors == []
    assert result.tables == ["auteur", "livre"]
    assert 'CREATE TABLE "auteur"' in result.sql
    assert len(client.calls) == 1
    assert client.calls[0]["user"] == DESCRIPTION


# ---------------------------------------------------------------------------
# 2. Échoue deux fois, puis réussit
# ---------------------------------------------------------------------------

def test_fails_twice_then_succeeds():
    bad_sql = with_now_default()
    client = ScriptedClient(NOT_JSON, bad_sql, VALID)

    result = generate_verified_draft(DESCRIPTION, client)

    assert result.attempts == 3
    assert [e.attempt for e in result.errors] == [1, 2]
    assert [e.stage for e in result.errors] == ["draft", "verification"]
    assert result.errors[0].message == "The AI response is not valid JSON."
    assert result.errors[1].message.startswith("SQLite rejected the schema:")
    assert "syntax error" in result.errors[1].message

    # 2e appel : l'essai 1 et son erreur exacte sont renvoyés à l'IA
    second = client.calls[1]["user"]
    assert NOT_JSON in second
    assert "The AI response is not valid JSON." in second

    # 3e appel : l'essai 2 et son erreur exacte
    third = client.calls[2]["user"]
    assert bad_sql in third
    assert result.errors[1].message in third

    # La description est rappelée à chaque fois, et seulement dans "user"
    systems = {call["system"] for call in client.calls}
    assert len(systems) == 1                      # même prompt système à chaque essai
    for call in client.calls:
        assert DESCRIPTION in call["user"]
        assert "ZORGLUB_42" not in call["system"]


# ---------------------------------------------------------------------------
# 3. Échoue trois fois (valeur par défaut de max_attempts)
# ---------------------------------------------------------------------------

def test_fails_three_times_raises_generation_error():
    client = ScriptedClient(NOT_JSON, "encore raté", "toujours pas")

    with pytest.raises(DraftGenerationError, match="after 3 attempts") as exc_info:
        generate_verified_draft(DESCRIPTION, client)

    err = exc_info.value
    assert len(client.calls) == 3               # jamais de 4e appel
    assert err.attempts == 3
    assert len(err.errors) == 3
    assert [e.attempt for e in err.errors] == [1, 2, 3]
    assert "Last error: The AI response is not valid JSON." in str(err)
    assert isinstance(err, DraftError)          # "except DraftError" l'attrape aussi


# ---------------------------------------------------------------------------
# 4. max_attempts=1
# ---------------------------------------------------------------------------

def test_single_attempt_fails_after_one_call():
    client = ScriptedClient(NOT_JSON)

    # Singulier : "1 attempt." (et non "1 attempts.")
    with pytest.raises(DraftGenerationError, match=r"after 1 attempt\. ") as exc_info:
        generate_verified_draft(DESCRIPTION, client, max_attempts=1)

    assert len(client.calls) == 1
    assert len(exc_info.value.errors) == 1


# ---------------------------------------------------------------------------
# 5. Panne du client : pas de nouvel essai
# ---------------------------------------------------------------------------

def test_client_failure_is_not_retried():
    client = ScriptedClient(RuntimeError("connection refused"), VALID)

    with pytest.raises(DraftError, match="AI client failed: connection refused") as exc_info:
        generate_verified_draft(DESCRIPTION, client)

    assert not isinstance(exc_info.value, DraftGenerationError)
    assert len(client.calls) == 1


# ---------------------------------------------------------------------------
# 6. Description vide : aucun appel
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("description", ["", "   ", None])
def test_empty_description_makes_no_call(description):
    client = ScriptedClient(VALID)

    with pytest.raises(DraftError, match="empty"):
        generate_verified_draft(description, client)

    assert client.calls == []


# ---------------------------------------------------------------------------
# 7. max_attempts hors limites : erreur du programmeur
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("max_attempts", [0, -1, MAX_ALLOWED_ATTEMPTS + 1])
def test_invalid_max_attempts_raises_value_error(max_attempts):
    client = ScriptedClient(VALID)

    with pytest.raises(ValueError, match="max_attempts"):
        generate_verified_draft(DESCRIPTION, client, max_attempts=max_attempts)

    assert client.calls == []


# ---------------------------------------------------------------------------
# 8. Essai précédent énorme : tronqué dans le message de correction
# ---------------------------------------------------------------------------

def test_huge_previous_response_is_truncated():
    huge = "x" * (MAX_FEEDBACK_CHARS + 500)

    message = build_retry_message(DESCRIPTION, huge, "The AI response is not valid JSON.")

    assert "x" * MAX_FEEDBACK_CHARS in message
    assert "x" * (MAX_FEEDBACK_CHARS + 1) not in message
    assert "[... truncated: 500 more characters]" in message
    assert DESCRIPTION in message
    assert "<error>\nThe AI response is not valid JSON.\n</error>" in message


def test_short_previous_response_is_not_truncated():
    message = build_retry_message(DESCRIPTION, "abc", "boom")
    assert "<previous_answer>\nabc\n</previous_answer>" in message
    assert "truncated" not in message

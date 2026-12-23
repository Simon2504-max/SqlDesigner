"""
test_ai_draft_parts.py — Les trois briques extraites de generate_draft (étape D1).

clean_description, call_client et parse_draft_response sont testées seules,
car la boucle de correction (ai/loop.py) les utilisera directement.
Aucun appel réseau.
"""
import json

import pytest

from ai.draft import (
    MAX_DESCRIPTION_LENGTH,
    DraftError,
    SchemaDraft,
    call_client,
    clean_description,
    parse_draft_response,
)

DRAFT = {
    "name": "Notes",
    "tables": [{"name": "note", "fields": [{"name": "id", "type": "INT", "is_primary_key": True}]}],
}


class EchoClient:
    """Faux client : renvoie une réponse fixe, ou lève une erreur, et note les appels."""

    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        if self.error is not None:
            raise self.error
        return self.response


# --- clean_description -------------------------------------------------------

def test_clean_description_strips_spaces():
    assert clean_description("  une base de notes \n") == "une base de notes"


@pytest.mark.parametrize("description", ["", "   ", None, "a" * (MAX_DESCRIPTION_LENGTH + 1)])
def test_clean_description_rejects_empty_or_too_long(description):
    with pytest.raises(DraftError):
        clean_description(description)


# --- call_client ---------------------------------------------------------------

def test_call_client_passes_system_and_user_unchanged():
    client = EchoClient(response="réponse")
    assert call_client(client, system="consignes", user="demande") == "réponse"
    assert client.calls == [("consignes", "demande")]


def test_call_client_wraps_client_exception():
    original = TimeoutError("timed out")
    with pytest.raises(DraftError, match="AI client failed: timed out") as exc_info:
        call_client(EchoClient(error=original), system="s", user="u")
    assert exc_info.value.__cause__ is original


# --- parse_draft_response --------------------------------------------------------

def test_parse_draft_response_accepts_valid_json_with_fences():
    draft = parse_draft_response(f"```json\n{json.dumps(DRAFT)}\n```")
    assert isinstance(draft, SchemaDraft)
    assert draft.tables[0].name == "note"


@pytest.mark.parametrize(
    "response, message",
    [
        (None, "did not return text"),
        ("pas du JSON", "not valid JSON"),
        ("[]", "The AI draft is invalid"),
    ],
)
def test_parse_draft_response_rejects_bad_responses(response, message):
    with pytest.raises(DraftError, match=message):
        parse_draft_response(response)

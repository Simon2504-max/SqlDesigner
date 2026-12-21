"""
routers/ai.py — Génération de schéma assistée par IA.

POST /ai/schema-draft : une description -> un brouillon VÉRIFIÉ (Pydantic + SQLite
en mémoire). Rien n'est écrit en base : l'utilisateur doit d'abord confirmer
(CLAUDE.md, règle 1).

Le client IA est fourni par la dépendance get_draft_client : les tests la
remplacent par un faux client (app.dependency_overrides), sans réseau.

Erreurs : l'utilisateur reçoit un message générique ; le détail va dans le
journal du serveur. La description n'est JAMAIS journalisée (seulement sa longueur).
"""
import logging
import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, StringConstraints

import models
from ai.anthropic_client import AnthropicDraftClient
from ai.draft import MAX_DESCRIPTION_LENGTH, DraftClient, DraftError, SchemaDraft
from ai.loop import DraftGenerationError, generate_verified_draft
from security import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai", tags=["IA"])

# Messages génériques montrés à l'utilisateur (jamais de détail interne)
AI_UNAVAILABLE = "AI generation is not available on this server."
GENERATION_FAILED = "The AI could not produce a valid schema. Try rephrasing your description."
AI_SERVICE_ERROR = "The AI service is temporarily unavailable. Please try again later."


# ---------------------------------------------------------------------------
# Dépendance : le client IA
# ---------------------------------------------------------------------------

def get_draft_client() -> DraftClient:
    """Fournit le vrai client IA, ou répond 503 si la fonction n'est pas disponible."""
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        logger.warning("AI generation unavailable: ANTHROPIC_API_KEY is not set.")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=AI_UNAVAILABLE)
    try:
        return AnthropicDraftClient(api_key=api_key)
    except ImportError:
        logger.warning("AI generation unavailable: the 'anthropic' package is not installed.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=AI_UNAVAILABLE
        ) from None


# ---------------------------------------------------------------------------
# Données échangées
# ---------------------------------------------------------------------------

class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_DESCRIPTION_LENGTH),
    ]


class DraftResponse(BaseModel):
    draft: SchemaDraft
    sql: str             # script SQLite vérifié
    warnings: list[str]  # avertissements non bloquants
    tables: list[str]    # tables créées lors de la vérification
    attempts: int        # nombre d'essais de l'IA


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.post("/schema-draft", response_model=DraftResponse)
def create_schema_draft(
    data: DraftRequest,
    # L'ordre compte : l'utilisateur est vérifié AVANT le client IA,
    # pour qu'un visiteur non connecté reçoive toujours 401.
    user: models.User = Depends(get_current_user),
    client: DraftClient = Depends(get_draft_client),
):
    """Propose un brouillon de schéma vérifié. Rien n'est écrit en base.

    Route "def" (pas "async def") : l'appel à l'IA est bloquant, FastAPI
    l'exécute donc dans un thread séparé sans figer le serveur.
    """
    description_length = len(data.description)  # on journalise la longueur, jamais le texte

    try:
        result = generate_verified_draft(data.description, client)
    except DraftGenerationError as err:
        logger.warning(
            "AI draft failed for user %s after %s attempts (description: %s chars). Errors: %s",
            user.id, err.attempts, description_length,
            [f"#{e.attempt} {e.stage}: {e.message}" for e in err.errors],
        )
        # 422 écrit en chiffres : le nom de la constante a changé selon les versions de Starlette
        raise HTTPException(status_code=422, detail=GENERATION_FAILED) from None
    except DraftError as err:
        logger.error(
            "AI service error for user %s (description: %s chars): %s",
            user.id, description_length, err,
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=AI_SERVICE_ERROR) from None

    logger.info(
        "AI draft produced for user %s in %s attempt(s) (description: %s chars).",
        user.id, result.attempts, description_length,
    )
    return DraftResponse(
        draft=result.draft,
        sql=result.sql,
        warnings=result.warnings,
        tables=result.tables,
        attempts=result.attempts,
    )

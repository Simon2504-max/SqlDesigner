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
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models
import schemas
from ai.anthropic_client import AnthropicDraftClient
from ai.draft import MAX_DESCRIPTION_LENGTH, DraftClient, DraftError, SchemaDraft
from ai.loop import DraftGenerationError, generate_verified_draft
from ai.verify import VerificationError, verify_draft
from database import get_db
from security import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai", tags=["IA"])

# Messages génériques montrés à l'utilisateur (jamais de détail interne)
AI_UNAVAILABLE = "AI generation is not available on this server."
GENERATION_FAILED = "The AI could not produce a valid schema. Try rephrasing your description."
AI_SERVICE_ERROR = "The AI service is temporarily unavailable. Please try again later."
INVALID_DRAFT = "The draft is invalid and was not saved."
DUPLICATE_NAME = "This name already exists here (duplicate)."  # même texte que main.py
SAVE_FAILED = "The schema could not be saved. Nothing was written."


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


# ---------------------------------------------------------------------------
# Étape E3 : appliquer un brouillon confirmé
# ---------------------------------------------------------------------------

def _add_relations(
    db: Session,
    draft: SchemaDraft,
    fields_by_name: dict[tuple[str, str], models.Field],
) -> None:
    """Crée les relations : les noms du brouillon (table, champ) deviennent des objets Field."""
    for r in draft.relations:
        db.add(models.Relation(
            field_from=fields_by_name[(r.from_table, r.from_field)],  # côté "un" (référencé)
            field_to=fields_by_name[(r.to_table, r.to_field)],        # côté "plusieurs"
            type=r.type,
        ))


def _create_schema_from_draft(db: Session, draft: SchemaDraft, owner_id: int) -> models.Schema:
    """Ajoute le schéma, ses tables, champs et relations à la session. NE valide PAS (pas de commit)."""
    schema = models.Schema(owner=owner_id, name=draft.name)  # propriétaire = utilisateur connecté
    db.add(schema)

    # Chaque objet est ajouté EXPLICITEMENT à la session : depuis SQLAlchemy 2.0,
    # écrire Table(parent_schema=schema) ne l'y ajoute plus automatiquement
    # (sans relation, tables et champs auraient été perdus en silence).
    fields_by_name: dict[tuple[str, str], models.Field] = {}
    for t in draft.tables:
        table = models.Table(name=t.name, parent_schema=schema)
        db.add(table)
        for position, f in enumerate(t.fields):  # position = ordre du brouillon
            field = models.Field(
                parent_table=table,
                name=f.name,
                type=f.type,
                length=f.length,
                is_primary_key=f.is_primary_key,
                is_nullable=f.is_nullable,
                is_unique=f.is_unique,
                default_value=f.default_value,
                position=position,
            )
            db.add(field)
            fields_by_name[(t.name, f.name)] = field

    # flush : schéma, tables et champs sont écrits DANS la transaction (pas encore définitifs).
    db.flush()
    _add_relations(db, draft, fields_by_name)
    db.flush()
    return schema


@router.post("/schema-draft/apply", response_model=schemas.SchemaRead, status_code=201)
def apply_schema_draft(
    payload: dict[str, Any] = Body(...),
    # Utilisateur vérifié en premier : 401 avant tout le reste.
    user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Crée en base le schéma décrit par un brouillon CONFIRMÉ par l'utilisateur.

    Le brouillon revient du navigateur : il a pu être modifié. Le serveur le
    revalide (SchemaDraft) et le revérifie (SQLite) TOUJOURS avant d'écrire.
    Le corps est reçu comme un dictionnaire et validé ici, pour renvoyer un
    message générique (le détail va dans le journal).
    """
    # 1. Revalidation (Pydantic)
    try:
        draft = SchemaDraft.model_validate(payload)
    except ValidationError as err:
        logger.warning(
            "Apply refused for user %s: invalid draft (%s errors): %s",
            user.id, err.error_count(),
            ["{}: {}".format(".".join(map(str, e["loc"])) or "draft", e["msg"]) for e in err.errors()[:5]],
        )
        raise HTTPException(status_code=422, detail=INVALID_DRAFT) from None

    # 2. Revérification (exécution sur SQLite en mémoire)
    try:
        verify_draft(draft)
    except VerificationError as err:
        logger.warning("Apply refused for user %s: verification failed: %s", user.id, err)
        raise HTTPException(status_code=422, detail=INVALID_DRAFT) from None

    # 3. Création en UNE transaction : tout ou rien.
    # (Comme POST /schemas/, deux schémas peuvent porter le même nom.)
    try:
        schema = _create_schema_from_draft(db, draft, user.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning("Apply refused for user %s: database constraint violated.", user.id, exc_info=True)
        raise  # -> gestionnaire existant de main.py : 409
    except Exception:
        db.rollback()
        logger.exception("Apply failed for user %s: nothing was written.", user.id)
        raise HTTPException(status_code=500, detail=SAVE_FAILED) from None

    db.refresh(schema)
    logger.info("Schema %s created from AI draft for user %s.", schema.id, user.id)
    return schema

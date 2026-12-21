"""
ai/loop.py — Boucle d'auto-correction : brouillon -> vérification -> correction.

À chaque essai :
  1. l'IA propose un brouillon (ai/draft.py) ;
  2. le code le valide (Pydantic) puis l'exécute sur SQLite en mémoire (ai/verify.py) ;
  3. en cas d'échec, on renvoie à l'IA SA réponse précédente et le message d'erreur
     EXACT produit par notre code, pour qu'elle corrige.

C'est toujours le code qui décide si un brouillon est acceptable, jamais l'IA.
Rien n'est écrit en base ici (CLAUDE.md, règle 1).

Le client n'a pas de mémoire (complete(system, user) ne se souvient de rien) :
chaque message de correction redonne la description, l'essai précédent et l'erreur.
"""
from typing import Literal

from pydantic import BaseModel

from ai.draft import (
    DraftClient,
    DraftError,
    SchemaDraft,
    build_system_prompt,
    call_client,
    clean_description,
    parse_draft_response,
)
from ai.verify import VerificationError, verify_draft

DEFAULT_MAX_ATTEMPTS = 3
MAX_ALLOWED_ATTEMPTS = 5
# Taille maximale de l'essai précédent recopié dans le message de correction
MAX_FEEDBACK_CHARS = 20_000


class AttemptError(BaseModel):
    """Un essai raté : son numéro, l'étape où il a échoué et le message exact."""

    attempt: int
    stage: Literal["draft", "verification"]
    message: str


class VerifiedDraft(BaseModel):
    """Un brouillon validé ET exécuté avec succès sur SQLite."""

    draft: SchemaDraft
    sql: str                     # script SQLite vérifié
    warnings: list[str]          # avertissements non bloquants de generate_sql
    tables: list[str]            # tables créées par SQLite
    attempts: int                # nombre d'essais utilisés (1 = du premier coup)
    errors: list[AttemptError]   # historique des échecs (vide si réussite du premier coup)


class DraftGenerationError(DraftError):
    """Aucun brouillon valide après tous les essais.

    Hérite de DraftError : "except DraftError" l'attrape aussi.
    Transporte l'historique, pour pouvoir l'afficher à l'utilisateur.
    """

    def __init__(self, message: str, attempts: int, errors: list[AttemptError]):
        super().__init__(message)
        self.attempts = attempts
        self.errors = errors


def build_retry_message(description: str, previous_response: object, error: str) -> str:
    """Message envoyé à l'IA pour qu'elle corrige son essai précédent."""
    previous = previous_response if isinstance(previous_response, str) else repr(previous_response)
    if len(previous) > MAX_FEEDBACK_CHARS:
        hidden = len(previous) - MAX_FEEDBACK_CHARS
        previous = previous[:MAX_FEEDBACK_CHARS] + f"\n[... truncated: {hidden} more characters]"

    return (
        "Original description:\n"
        f"<description>\n{description}\n</description>\n"
        "\n"
        "Your previous answer:\n"
        f"<previous_answer>\n{previous}\n</previous_answer>\n"
        "\n"
        "It was rejected with this error:\n"
        f"<error>\n{error}\n</error>\n"
        "\n"
        "Fix the problem and reply with the complete corrected JSON object only."
    )


def generate_verified_draft(
    description: str,
    client: DraftClient,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> VerifiedDraft:
    """Demande un brouillon, le vérifie, et laisse l'IA corriger au plus max_attempts fois.

    Lève :
      ValueError           max_attempts hors de 1..MAX_ALLOWED_ATTEMPTS (erreur du programmeur)
      DraftError           description refusée, ou client IA en panne (pas de nouvel essai)
      DraftGenerationError aucun essai réussi (contient .attempts et .errors)
    """
    if not 1 <= max_attempts <= MAX_ALLOWED_ATTEMPTS:
        raise ValueError(f"max_attempts must be between 1 and {MAX_ALLOWED_ATTEMPTS}, got {max_attempts}.")

    description = clean_description(description)  # vide ou trop longue : aucun appel au client
    system = build_system_prompt()                # identique à chaque essai
    user = description                            # 1er essai : la description seule
    errors: list[AttemptError] = []

    for attempt in range(1, max_attempts + 1):
        # Une panne du client n'est pas une erreur de l'IA : on ne réessaie pas.
        response = call_client(client, system=system, user=user)

        try:
            draft = parse_draft_response(response)   # lève DraftError
            verification = verify_draft(draft)      # lève VerificationError
        except (DraftError, VerificationError) as err:
            stage = "draft" if isinstance(err, DraftError) else "verification"
            errors.append(AttemptError(attempt=attempt, stage=stage, message=str(err)))
            user = build_retry_message(description, response, str(err))
            continue

        return VerifiedDraft(
            draft=draft,
            sql=verification.sql,
            warnings=verification.warnings,
            tables=verification.tables,
            attempts=attempt,
            errors=errors,
        )

    raise DraftGenerationError(
        f"Could not get a valid draft after {max_attempts} attempt{'s' if max_attempts > 1 else ''}. "
        f"Last error: {errors[-1].message}",
        attempts=max_attempts,
        errors=errors,
    )

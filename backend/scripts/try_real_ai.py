"""
scripts/try_real_ai.py — Essai MANUEL de la génération de schéma avec la vraie API Claude.

Utilisation (depuis le dossier backend) :
    python scripts\\try_real_ai.py "Une bibliothèque avec des auteurs et des livres"
    python scripts\\try_real_ai.py "..." --max-attempts 3

- La clé est lue dans ANTHROPIC_API_KEY (environnement, ou fichier .env du backend).
  Elle n'est JAMAIS affichée, même dans les messages d'erreur.
- Le modèle vient de SQLDESIGNER_AI_MODEL (défaut : voir ai/anthropic_client.py).
- Par défaut, UN SEUL essai, donc un seul appel à l'IA (--max-attempts pour en
  autoriser plus, jusqu'à 5). Note : en cas de panne réseau, le SDK réessaie
  lui-même la même requête (2 fois au maximum).
- Rien n'est écrit en base : le brouillon est seulement vérifié sur SQLite en mémoire.

Ce script n'est PAS lancé par pytest (il n'est pas dans tests/).
"""
import argparse
import os
import sys
import time
import traceback
from pathlib import Path

# Permet "python scripts\try_real_ai.py" depuis backend/ : on ajoute le dossier
# backend au chemin d'import, pour que "import ai...", "import models"… fonctionnent.
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR / ".env")  # lit backend/.env s'il existe (sans écraser l'environnement)

from ai.anthropic_client import MODEL_ENV_VAR, AnthropicDraftClient  # noqa: E402
from ai.draft import MAX_DESCRIPTION_LENGTH, DraftError  # noqa: E402
from ai.loop import MAX_ALLOWED_ATTEMPTS, DraftGenerationError, generate_verified_draft  # noqa: E402


def redact(text: str, secret: str) -> str:
    """Masque la clé si jamais elle apparaissait dans un message (par précaution)."""
    return text.replace(secret, "***") if secret else text


def main() -> int:
    parser = argparse.ArgumentParser(description="Essai manuel : description -> brouillon vérifié (vraie API).")
    parser.add_argument("description", help="La base de données à concevoir, en langage naturel.")
    parser.add_argument(
        "--max-attempts", type=int, default=1, choices=range(1, MAX_ALLOWED_ATTEMPTS + 1),
        metavar=f"1-{MAX_ALLOWED_ATTEMPTS}",
        help="Nombre maximal d'essais (défaut : 1, soit un seul appel à l'IA).",
    )
    args = parser.parse_args()

    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        print("Erreur : la variable d'environnement ANTHROPIC_API_KEY n'est pas définie.", file=sys.stderr)
        print("Définis-la dans ce terminal (ou dans backend/.env), puis relance le script.", file=sys.stderr)
        return 2

    if len(args.description.strip()) > MAX_DESCRIPTION_LENGTH:
        print(f"Erreur : la description dépasse {MAX_DESCRIPTION_LENGTH} caractères.", file=sys.stderr)
        return 2

    try:
        client = AnthropicDraftClient(api_key=api_key)
    except ImportError as err:
        print(f"Échec d'import : {err}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        print("Si c'est le paquet 'anthropic' qui manque :  "
              ".venv\\Scripts\\python.exe -m pip install anthropic", file=sys.stderr)
        return 2

    source = "variable " + MODEL_ENV_VAR if os.getenv(MODEL_ENV_VAR, "").strip() else "valeur par défaut"
    print(f"Modèle utilisé   : {client.model} ({source})")
    print(f"Repli si refus   : {'oui' if client.uses_fallback else 'non'}")
    print(f"Essais autorisés : {args.max_attempts}")
    print("Appel en cours…\n")

    start = time.perf_counter()
    try:
        result = generate_verified_draft(args.description, client, max_attempts=args.max_attempts)
    except DraftGenerationError as err:
        duration = time.perf_counter() - start
        print(f"ÉCHEC après {err.attempts} essai(s), en {duration:.1f} s.", file=sys.stderr)
        for e in err.errors:
            print(f"  essai {e.attempt} ({e.stage}) : {redact(e.message, api_key)}", file=sys.stderr)
        return 1
    except DraftError as err:
        duration = time.perf_counter() - start
        print(f"ÉCHEC en {duration:.1f} s : {redact(str(err), api_key)}", file=sys.stderr)
        return 1
    duration = time.perf_counter() - start

    print(f"Essais           : {result.attempts}")
    print(f"Durée            : {duration:.1f} s")
    print(f"Schéma proposé   : {result.draft.name}")
    print(f"Tables           : {', '.join(result.tables)}")
    if result.errors:
        print("Essais ratés avant la réussite :")
        for e in result.errors:
            print(f"  essai {e.attempt} ({e.stage}) : {redact(e.message, api_key)}")
    if result.warnings:
        print("Avertissements :")
        for w in result.warnings:
            print(f"  - {w}")
    print("\n----- SQL vérifié (SQLite) -----")
    print(result.sql)
    return 0


if __name__ == "__main__":
    sys.exit(main())

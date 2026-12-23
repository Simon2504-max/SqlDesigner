"""
ai/draft.py — Brouillon de schéma proposé par l'IA.

Un brouillon n'existe pas encore en base : il n'a donc pas d'identifiants (UUID).
Les relations désignent les champs par leur NOM (ex. auteur.id).

Toute réponse de l'IA passe par SchemaDraft avant d'être utilisée :
on ne lui fait jamais confiance directement (CLAUDE.md, règle 2).

Les types de base (nom SQL, type SQL, type de relation) viennent de schemas.py,
pour que les règles soient exactement les mêmes que dans le reste de l'API.
"""
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from schemas import NonEmptyStr, RelationType, SqlIdentifier, SqlType

# Ajouts de l'étape B2 (génération du brouillon)
import json
import re
from typing import Protocol

from pydantic import ValidationError

# Ajouts de l'étape C1 (nom du brouillon sans caractère de contrôle)
import unicodedata

from pydantic import field_validator

from models import SQL_TYPES

# Limites : une réponse démesurée de l'IA est refusée plutôt qu'acceptée.
MAX_TABLES = 30
MAX_FIELDS_PER_TABLE = 50
MAX_RELATIONS = 100


class DraftModel(BaseModel):
    """Base des modèles du brouillon : toute clé inconnue est refusée.

    Si l'IA invente une clé (ex. "foreign_key"), c'est qu'elle n'a pas suivi
    le format : mieux vaut le signaler que l'ignorer en silence.
    """

    model_config = ConfigDict(extra="forbid")


class FieldDraft(DraftModel):
    name: SqlIdentifier
    type: SqlType
    length: Optional[int] = Field(default=None, ge=1, le=65535)
    is_primary_key: bool = False
    is_nullable: bool = True
    is_unique: bool = False
    # 255 = taille de la colonne default_value dans models.py
    default_value: Optional[Annotated[str, StringConstraints(max_length=255)]] = None

    @model_validator(mode="after")
    def cle_primaire_jamais_vide(self):
        """Même règle que FieldCreate : une clé primaire est toujours NOT NULL."""
        if self.is_primary_key:
            self.is_nullable = False
        return self


class TableDraft(DraftModel):
    name: SqlIdentifier
    fields: list[FieldDraft] = Field(min_length=1, max_length=MAX_FIELDS_PER_TABLE)

    @model_validator(mode="after")
    def noms_de_champs_uniques(self):
        """Deux champs d'une même table ne peuvent pas avoir le même nom.

        La comparaison ignore la casse : pour SQLite, "Nom" et "nom" sont
        le même nom de colonne.
        """
        seen: set[str] = set()
        for f in self.fields:
            key = f.name.lower()
            if key in seen:
                raise ValueError(f'Duplicate field "{f.name}" in table "{self.name}".')
            seen.add(key)
        return self


class RelationDraft(DraftModel):
    """Lien entre deux champs, désignés par leur nom.

    Même convention que models.py :
      from_* = champ RÉFÉRENCÉ, côté "un"           (ex. auteur.id)
      to_*   = champ qui RÉFÉRENCE, côté "plusieurs" (ex. livre.auteur_id)
    """

    from_table: SqlIdentifier
    from_field: SqlIdentifier
    to_table: SqlIdentifier
    to_field: SqlIdentifier
    type: RelationType

    @model_validator(mode="after")
    def deux_champs_differents(self):
        if (self.from_table, self.from_field) == (self.to_table, self.to_field):
            raise ValueError("A relation must link two different fields.")
        return self


class SchemaDraft(DraftModel):
    name: NonEmptyStr
    tables: list[TableDraft] = Field(min_length=1, max_length=MAX_TABLES)
    relations: list[RelationDraft] = Field(default_factory=list, max_length=MAX_RELATIONS)

    @field_validator("name")
    @classmethod
    def nom_sans_caractere_de_controle(cls, value: str) -> str:
        """Refuse les retours à la ligne et les caractères invisibles dans le nom.

        Catégories Unicode refusées :
          C*      contrôle (\\n, \\r, \\t, \\x00…) et formatage invisible (ex. \\u202e)
          Zl, Zp  séparateurs de ligne et de paragraphe (\\u2028, \\u2029)
        Les espaces ordinaires et les accents restent permis.
        """
        for char in value:
            category = unicodedata.category(char)
            if category.startswith("C") or category in ("Zl", "Zp"):
                raise ValueError("The schema name must not contain line breaks or control characters.")
        return value

    @model_validator(mode="after")
    def schema_coherent(self):
        """Vérifie les règles qui portent sur plusieurs tables à la fois."""
        # 1. Noms de tables uniques (casse ignorée, comme uq_table_name_per_schema)
        seen: set[str] = set()
        for t in self.tables:
            key = t.name.lower()
            if key in seen:
                raise ValueError(f'Duplicate table "{t.name}".')
            seen.add(key)

        # 2. Chaque relation pointe vers des champs qui existent (nom exact)
        fields_of = {t.name: {f.name for f in t.fields} for t in self.tables}
        for r in self.relations:
            for table, field in ((r.from_table, r.from_field), (r.to_table, r.to_field)):
                if table not in fields_of:
                    raise ValueError(f'Relation refers to unknown table "{table}".')
                if field not in fields_of[table]:
                    raise ValueError(f'Relation refers to unknown field "{table}.{field}".')
        return self


# ---------------------------------------------------------------------------
# Étape B2 : demander un brouillon à l'IA
# ---------------------------------------------------------------------------

MAX_DESCRIPTION_LENGTH = 2000

# Nombre maximum d'erreurs de validation recopiées dans le message de DraftError
MAX_REPORTED_ERRORS = 5


class DraftClient(Protocol):
    """Ce que generate_draft attend d'un client IA : une seule méthode.

    Le vrai client (plus tard) et le faux client des tests ont tous les deux
    cette méthode : generate_draft accepte donc l'un comme l'autre.
    """

    def complete(self, system: str, user: str) -> str: ...


class DraftError(Exception):
    """Le brouillon n'a pas pu être obtenu (description refusée, IA en panne, réponse invalide)."""


def build_system_prompt() -> str:
    """Consignes données à l'IA, avec le format JSON attendu.

    Le JSON Schema est produit à partir de SchemaDraft : si les modèles
    changent, le prompt change avec eux.
    """
    json_schema = json.dumps(SchemaDraft.model_json_schema(), indent=2)
    return (
        "You design relational database schemas.\n"
        "The user describes the database they need. Reply with ONLY one JSON object "
        "that follows the JSON Schema below: no explanation, no text before or after.\n"
        "\n"
        "Rules:\n"
        f"- Allowed field types (exactly these): {', '.join(SQL_TYPES)}.\n"
        "- Language: ALWAYS write the schema name, table names and field names in English, "
        "even when the description is in another language: translate the terms of the "
        "description (e.g. \"livre\" -> book, \"date de naissance\" -> birth_date).\n"
        "- Table and field names: snake_case (lowercase words joined by _), "
        "letters, digits and _ only, starting with a letter or _.\n"
        "- Table names are singular (e.g. book, not books; author, not authors).\n"
        "- Give every table a primary key.\n"
        "- Default values: use CURRENT_TIMESTAMP, CURRENT_DATE or CURRENT_TIME; "
        "never NOW() or other function calls.\n"
        "- Relations: from_table/from_field is the REFERENCED field (the \"one\" side, "
        "e.g. author.id); to_table/to_field is the field that REFERENCES it "
        "(the \"many\" side, e.g. book.author_id). Types: OO (one-to-one), "
        "OM (one-to-many), MM (many-to-many).\n"
        "- Relations must use the exact table and field names defined in \"tables\".\n"
        "\n"
        "JSON Schema:\n"
        f"{json_schema}\n"
    )


# Reconnaît une réponse entourée de balises de code Markdown :
#   ^```        commence par trois accents graves
#   (?:json)?   éventuellement suivis de "json" (groupe non capturé, facultatif)
#   \s*         des espaces ou retours à la ligne
#   (.*?)       LE CONTENU, capturé (le plus court possible)
#   \s*```$     des espaces puis trois accents graves à la toute fin
# re.DOTALL : le "." accepte aussi les retours à la ligne (le JSON en contient).
_CODE_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def strip_code_fences(text: str) -> str:
    """Retire les balises ```json … ``` autour de la réponse, si elles sont là."""
    text = text.strip()
    match = _CODE_FENCE.fullmatch(text)
    return match.group(1) if match else text


def _describe_errors(err: ValidationError) -> str:
    """Résumé lisible des erreurs, ex. 'tables.0.fields.1.type: Value error, …'."""
    parts = []
    for e in err.errors()[:MAX_REPORTED_ERRORS]:
        location = ".".join(str(p) for p in e["loc"]) or "draft"
        parts.append(f"{location}: {e['msg']}")
    if err.error_count() > MAX_REPORTED_ERRORS:
        parts.append(f"(+{err.error_count() - MAX_REPORTED_ERRORS} more)")
    return "; ".join(parts)


# Étape D1 : generate_draft est découpée en trois briques réutilisables
# (la boucle de correction de ai/loop.py les utilise aussi). Comportement inchangé.

def clean_description(description: Optional[str]) -> str:
    """Retire les espaces autour ; refuse une description vide ou trop longue."""
    description = (description or "").strip()
    if not description:
        raise DraftError("The description is empty.")
    if len(description) > MAX_DESCRIPTION_LENGTH:
        raise DraftError(
            f"The description is too long ({len(description)} characters, "
            f"maximum {MAX_DESCRIPTION_LENGTH})."
        )
    return description


def call_client(client: DraftClient, system: str, user: str) -> object:
    """Appelle le client IA ; toute exception du client devient une DraftError.

    Renvoie ce que le client a renvoyé, SANS le vérifier : c'est le rôle de
    parse_draft_response (d'où le type "object" plutôt que "str").
    """
    try:
        return client.complete(system=system, user=user)
    except Exception as err:  # réseau, quota, clé absente… (pas Ctrl+C)
        raise DraftError(f"AI client failed: {err}") from err


def parse_draft_response(response: object) -> SchemaDraft:
    """Transforme la réponse brute de l'IA en SchemaDraft validé, ou lève une DraftError."""
    if not isinstance(response, str):
        raise DraftError("The AI client did not return text.")

    try:
        return SchemaDraft.model_validate_json(strip_code_fences(response))
    except ValidationError as err:
        if any(e["type"] == "json_invalid" for e in err.errors()):
            raise DraftError("The AI response is not valid JSON.") from err
        raise DraftError(f"The AI draft is invalid: {_describe_errors(err)}") from err


def generate_draft(description: str, client: DraftClient) -> SchemaDraft:
    """Demande un brouillon à l'IA et le renvoie SEULEMENT s'il est valide.

    Rien n'est écrit en base ici : c'est une simple proposition.
    Toute erreur devient une DraftError.
    """
    description = clean_description(description)
    response = call_client(client, system=build_system_prompt(), user=description)
    return parse_draft_response(response)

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

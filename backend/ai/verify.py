"""
ai/verify.py — Vérifie un brouillon en l'exécutant sur une base SQLite en mémoire.

Étapes :
  1. Adaptateur : le brouillon (SchemaDraft) prend la forme attendue par
     sql_export.generate_sql (qui lit des attributs comme schema.tables, f.relations_from…).
  2. generate_sql produit le script SQL (dialecte sqlite) — sql_export.py n'est pas modifié.
  3. Le script est exécuté sur sqlite3 en mémoire (aucun fichier), sous la surveillance
     d'un "autorisateur" qui ne laisse passer que la création de tables et d'index.
  4. PRAGMA foreign_key_check : SQLite ne contrôle pas les clés étrangères au CREATE TABLE,
     on le lui demande explicitement.

Défense en profondeur contre l'injection SQL :
  - le nom du brouillon est déjà validé (ai/draft.py, pas de retour à la ligne) ;
  - il n'est de toute façon JAMAIS transmis à generate_sql (nom neutre) ;
  - l'autorisateur refuse tout ce qui n'est pas explicitement permis (ATTACH, DROP, INSERT…).
"""
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from typing import Optional

from pydantic import BaseModel

from ai.draft import SchemaDraft
from sql_export import generate_sql

# Nom écrit dans le commentaire "-- Schema: …" du script : jamais celui du brouillon.
VERIFY_SCHEMA_NAME = "draft_verification"


class VerificationError(Exception):
    """Le brouillon n'a pas passé l'exécution sur SQLite (le message vient de SQLite)."""


class VerificationResult(BaseModel):
    sql: str              # script SQLite qui a été exécuté
    warnings: list[str]   # avertissements de generate_sql (non bloquants)
    tables: list[str]     # tables réellement créées par SQLite, triées par nom


# ---------------------------------------------------------------------------
# 1. Adaptateur : SchemaDraft -> objets lus par generate_sql
# ---------------------------------------------------------------------------
# generate_sql attend normalement des objets models.Schema / Table / Field / Relation.
# Il ne fait que LIRE leurs attributs : de petits objets ayant les mêmes attributs
# suffisent, sans passer par la base de données.

@dataclass
class _ExportRelation:
    id: int
    value_from: str   # id du champ RÉFÉRENCÉ (côté "un"), ex. "auteur.id"
    value_to: str     # id du champ qui RÉFÉRENCE (côté "plusieurs"), ex. "livre.auteur_id"
    type: str


@dataclass
class _ExportField:
    id: str           # "table.champ" : unique et lisible
    name: str
    type: str
    length: Optional[int]
    is_primary_key: bool
    is_nullable: bool
    is_unique: bool
    default_value: Optional[str]
    relations_from: list[_ExportRelation] = field(default_factory=list)


@dataclass
class _ExportTable:
    id: str
    name: str
    fields: list[_ExportField]


@dataclass
class _ExportSchema:
    name: str
    tables: list[_ExportTable]


def draft_to_export_schema(draft: SchemaDraft) -> _ExportSchema:
    """Donne au brouillon la forme attendue par generate_sql (ordre du brouillon conservé)."""
    tables: list[_ExportTable] = []
    fields_by_id: dict[str, _ExportField] = {}

    for t in draft.tables:
        fields = []
        for f in t.fields:
            export_field = _ExportField(
                id=f"{t.name}.{f.name}",
                name=f.name,
                type=f.type,
                length=f.length,
                is_primary_key=f.is_primary_key,
                is_nullable=f.is_nullable,
                is_unique=f.is_unique,
                default_value=f.default_value,
            )
            fields.append(export_field)
            fields_by_id[export_field.id] = export_field
        tables.append(_ExportTable(id=t.name, name=t.name, fields=fields))

    for number, r in enumerate(draft.relations):
        relation = _ExportRelation(
            id=number,
            value_from=f"{r.from_table}.{r.from_field}",
            value_to=f"{r.to_table}.{r.to_field}",
            type=r.type,
        )
        # Normalement impossible (SchemaDraft le vérifie), mais on ne suppose rien.
        for field_id in (relation.value_from, relation.value_to):
            if field_id not in fields_by_id:
                raise VerificationError(f'Relation refers to unknown field "{field_id}".')
        # generate_sql parcourt les relations depuis le champ référencé (relations_from).
        fields_by_id[relation.value_from].relations_from.append(relation)

    return _ExportSchema(name=VERIFY_SCHEMA_NAME, tables=tables)


# ---------------------------------------------------------------------------
# 2. Autorisateur : liste blanche des actions permises à SQLite
# ---------------------------------------------------------------------------
# SQLite appelle cette fonction AVANT chaque action. Liste établie par expérience
# (créer une table demande aussi d'écrire dans sqlite_master, le catalogue interne).

def _authorizer(action: int, arg1, arg2, db_name, trigger) -> int:
    # Ce que l'on veut : créer des tables et des index (y compris les index
    # automatiques de UNIQUE), dans la base principale uniquement.
    if action in (sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX) and db_name == "main":
        return sqlite3.SQLITE_OK

    # Première ligne écrite par generate_sql : PRAGMA foreign_keys = ON
    if action == sqlite3.SQLITE_PRAGMA and arg1 == "foreign_keys" and (arg2 or "").upper() == "ON":
        return sqlite3.SQLITE_OK

    # Écritures INTERNES de SQLite dans son catalogue quand il crée une table.
    # (Une écriture directe dans sqlite_master est de toute façon refusée par SQLite
    # tant que PRAGMA writable_schema est désactivé — et ce PRAGMA est refusé ici.)
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE) and arg1 == "sqlite_master" \
            and db_name == "main":
        return sqlite3.SQLITE_OK

    # Demandés par CREATE INDEX. READ ne permet pas de lire des données :
    # il faudrait aussi SQLITE_SELECT, qui est refusé.
    if action in (sqlite3.SQLITE_READ, sqlite3.SQLITE_REINDEX) and db_name == "main":
        return sqlite3.SQLITE_OK

    # Tout le reste est refusé : ATTACH, DROP, INSERT/UPDATE/DELETE de données,
    # autres PRAGMA, VIEW, TRIGGER, SELECT, TEMP…
    return sqlite3.SQLITE_DENY


def execute_restricted(conn: sqlite3.Connection, sql: str) -> None:
    """Exécute un script SQL sous la surveillance de l'autorisateur."""
    conn.set_authorizer(_authorizer)
    try:
        conn.executescript(sql)
    except sqlite3.Error as err:
        raise VerificationError(f"SQLite rejected the schema: {err}") from err
    finally:
        conn.set_authorizer(None)


# ---------------------------------------------------------------------------
# 3. Point d'entrée
# ---------------------------------------------------------------------------

def verify_draft(draft: SchemaDraft) -> VerificationResult:
    """Exécute le brouillon sur SQLite en mémoire. Rien n'est écrit sur le disque."""
    export_schema = draft_to_export_schema(draft)  # lève déjà VerificationError si besoin
    try:
        export = generate_sql(export_schema, dialect="sqlite")
    except Exception as err:  # bug ou cas imprévu dans sql_export.py (pas Ctrl+C)
        raise VerificationError(f"SQL generation failed: {err}") from err

    # closing() garantit conn.close(), même en cas d'erreur.
    # (Attention : "with sqlite3.connect(...)" seul ne ferme PAS la connexion.)
    with closing(sqlite3.connect(":memory:")) as conn:
        execute_restricted(conn, export.sql)

        # Les requêtes suivantes sont du texte fixe écrit ici : l'autorisateur est retiré.
        try:
            problems = conn.execute("PRAGMA foreign_key_check").fetchall()
        except sqlite3.Error as err:
            raise VerificationError(f"SQLite rejected a foreign key: {err}") from err
        if problems:
            raise VerificationError(f"SQLite found foreign key problems: {problems}")

        rows = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite!_%' ESCAPE '!' "
            "ORDER BY name"
        ).fetchall()

    return VerificationResult(
        sql=export.sql,
        warnings=export.warnings,
        tables=[name for (name,) in rows],
    )

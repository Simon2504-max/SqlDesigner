"""
test_ai_verify.py — Vérification d'un brouillon sur SQLite en mémoire (ai/verify.py).

Aucun appel réseau. Les seuls fichiers possibles sont dans tmp_path (dossier
temporaire fourni par pytest), et les tests vérifient justement qu'il n'y en a pas.
"""
import sqlite3
from contextlib import closing

import pytest

from ai import verify
from ai.draft import SchemaDraft
from ai.verify import (
    VERIFY_SCHEMA_NAME,
    VerificationError,
    draft_to_export_schema,
    execute_restricted,
    verify_draft,
)


def base_draft() -> dict:
    """Un brouillon correct : des auteurs et leurs livres (propre à ce fichier de test)."""
    return {
        "name": "Bibliothèque",
        "tables": [
            {
                "name": "auteur",
                "fields": [
                    {"name": "id", "type": "SERIAL", "is_primary_key": True},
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
                "type": "OM",
            }
        ],
    }


def make_draft(data=None) -> SchemaDraft:
    return SchemaDraft.model_validate(data or base_draft())


# ---------------------------------------------------------------------------
# Adaptateur
# ---------------------------------------------------------------------------

def test_adapter_uses_neutral_name_and_keeps_order():
    schema = draft_to_export_schema(make_draft())

    assert schema.name == VERIFY_SCHEMA_NAME
    assert [t.name for t in schema.tables] == ["auteur", "livre"]
    assert [f.id for f in schema.tables[1].fields] == ["livre.id", "livre.titre", "livre.auteur_id"]


def test_adapter_attaches_relation_to_referenced_field():
    schema = draft_to_export_schema(make_draft())
    auteur_id = schema.tables[0].fields[0]

    assert len(auteur_id.relations_from) == 1
    relation = auteur_id.relations_from[0]
    assert (relation.value_from, relation.value_to, relation.type) == ("auteur.id", "livre.auteur_id", "OM")


# ---------------------------------------------------------------------------
# Exécution sur SQLite
# ---------------------------------------------------------------------------

def test_valid_draft_is_verified():
    result = verify_draft(make_draft())

    assert result.tables == ["auteur", "livre"]
    assert 'CREATE TABLE "auteur"' in result.sql
    assert 'FOREIGN KEY ("auteur_id") REFERENCES "auteur" ("id")' in result.sql
    assert f"-- Schema: {VERIFY_SCHEMA_NAME}" in result.sql
    assert "Bibliothèque" not in result.sql   # le vrai nom n'est jamais transmis
    assert result.warnings == []


def test_many_to_many_creates_junction_table():
    data = base_draft()
    data["relations"] = [
        {"from_table": "auteur", "from_field": "id", "to_table": "livre", "to_field": "id", "type": "MM"}
    ]
    assert verify_draft(make_draft(data)).tables == ["auteur", "auteur_livre", "livre"]


def test_default_with_apostrophe_is_accepted():
    data = base_draft()
    data["tables"][1]["fields"][1]["default_value"] = "l'auteur"
    result = verify_draft(make_draft(data))
    assert "DEFAULT 'l''auteur'" in result.sql


def test_default_now_is_rejected_by_sqlite():
    data = base_draft()
    data["tables"][1]["fields"].append({"name": "cree_le", "type": "TIMESTAMP", "default_value": "NOW()"})
    with pytest.raises(VerificationError, match="syntax error"):
        verify_draft(make_draft(data))


def test_foreign_key_to_non_unique_column_is_rejected():
    data = base_draft()
    data["relations"] = [
        {"from_table": "auteur", "from_field": "nom", "to_table": "livre", "to_field": "titre", "type": "OM"}
    ]
    with pytest.raises(VerificationError, match="foreign key mismatch"):
        verify_draft(make_draft(data))


def test_table_without_primary_key_gives_warning():
    data = base_draft()
    data["tables"].append({"name": "note", "fields": [{"name": "texte", "type": "TEXT"}]})
    result = verify_draft(make_draft(data))

    assert "note" in result.tables
    assert any("no primary key" in w for w in result.warnings)


def test_sql_generation_failure_becomes_verification_error(monkeypatch):
    """Si generate_sql plante, l'appelant reçoit une VerificationError claire."""
    original = KeyError("auteur.id")

    def broken_generate_sql(schema, dialect="postgresql"):
        raise original

    # verify.py a fait "from sql_export import generate_sql" : c'est le nom
    # generate_sql DANS le module ai.verify qu'il faut remplacer.
    monkeypatch.setattr(verify, "generate_sql", broken_generate_sql)

    with pytest.raises(VerificationError, match="SQL generation failed: 'auteur.id'") as exc_info:
        verify_draft(make_draft())
    assert exc_info.value.__cause__ is original


def test_connection_is_closed_even_on_error(monkeypatch):
    """closing() doit fermer la connexion, même quand SQLite refuse le script."""
    opened = []
    real_connect = sqlite3.connect

    def spy_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    monkeypatch.setattr(verify.sqlite3, "connect", spy_connect)
    data = base_draft()
    data["tables"][0]["fields"][1]["default_value"] = "NOW()"

    with pytest.raises(VerificationError):
        verify_draft(make_draft(data))

    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].execute("SELECT 1")


# ---------------------------------------------------------------------------
# Sécurité
# ---------------------------------------------------------------------------

def test_malicious_name_never_reaches_sqlite(tmp_path, monkeypatch):
    """Cas malveillant : même si la validation du nom était contournée,
    le nom n'est jamais transmis à generate_sql, donc ATTACH n'est jamais exécuté."""
    monkeypatch.chdir(tmp_path)
    evil = tmp_path / "evil.db"
    valid = make_draft()
    # model_construct crée le modèle SANS validation : on simule un contournement.
    draft = SchemaDraft.model_construct(
        name=f"x\nATTACH DATABASE '{evil}' AS evil; --",
        tables=valid.tables,
        relations=valid.relations,
    )

    result = verify_draft(draft)

    assert result.tables == ["auteur", "livre"]
    assert "ATTACH" not in result.sql
    assert not evil.exists()
    assert list(tmp_path.iterdir()) == []


FORBIDDEN = [
    ("attach", "ATTACH DATABASE '{evil}' AS evil;"),
    ("drop table", 'DROP TABLE "existante";'),
    ("insert data", 'INSERT INTO "existante" VALUES (1);'),
    ("other pragma", "PRAGMA writable_schema = ON;"),
    ("create view", "CREATE VIEW v AS SELECT 1;"),
    ("create trigger", 'CREATE TRIGGER tg AFTER INSERT ON "existante" BEGIN SELECT 1; END;'),
    ("create table as select", 'CREATE TABLE copie AS SELECT * FROM "existante";'),
    ("pragma foreign_keys off", "PRAGMA foreign_keys = OFF;"),
]


@pytest.mark.parametrize("label, sql", FORBIDDEN, ids=[label for label, _ in FORBIDDEN])
def test_authorizer_blocks_forbidden_actions(tmp_path, label, sql):
    evil = tmp_path / "evil.db"
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute('CREATE TABLE "existante" ("x" INTEGER)')  # préparée AVANT l'autorisateur

        with pytest.raises(VerificationError, match="not authorized"):
            execute_restricted(conn, sql.format(evil=evil))

    assert not evil.exists()


def test_direct_write_to_sqlite_master_is_refused():
    """L'autorisateur laisse passer les écritures INTERNES dans sqlite_master ;
    une écriture directe reste refusée par SQLite lui-même."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute('CREATE TABLE "existante" ("x" INTEGER)')
        with pytest.raises(VerificationError):
            execute_restricted(conn, "UPDATE sqlite_master SET sql = 'x';")

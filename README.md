# SqlDesigner

**Design relational databases visually, then export them to ready-to-run SQL.**

SqlDesigner is a full-stack web application: you create tables, fields and relationships
in a simple editor, explore them in two kinds of diagrams, and generate a SQL script for
PostgreSQL, MySQL or SQLite — with primary keys, constraints, foreign keys and junction tables.

![Schema editor](docs/screenshots/editor.png)

## Features

- **Schema editor** — schemas, tables and fields with 27 SQL types, length, default value and
  constraints (`PRIMARY KEY`, `NOT NULL`, `UNIQUE`). Everything can be renamed, edited and deleted.
- **Relationships** — one-to-one, one-to-many and many-to-many, drawn field to field.
- **Interactive diagram (EML)** — automatic layout, zoom, drag & drop, minimap.
- **Entity-relationship diagram (DSD)** — standard crow's-foot ER diagram (Mermaid),
  downloadable as SVG.
- **SQL export** — PostgreSQL, MySQL and SQLite dialects, with:
  - composite primary keys, `NOT NULL`, `UNIQUE`, `DEFAULT`;
  - foreign keys in the right direction (`ALTER TABLE … ADD CONSTRAINT`, or inline for SQLite);
  - automatic junction tables for many-to-many relations;
  - warnings for likely mistakes (table without primary key, foreign key to a non-unique column, type mismatch).
- **Secure accounts** — bcrypt password hashing, JWT authentication; every user only sees their own schemas.
- **Clear error messages** — duplicates, invalid names and other mistakes are explained in the interface.

| Interactive diagram (EML) | ER diagram (DSD) | SQL export |
|---|---|---|
| ![EML](docs/screenshots/eml.png) | ![DSD](docs/screenshots/dsd.png) | ![Export](docs/screenshots/export.png) |

## Tech stack

| Layer    | Technologies |
|----------|--------------|
| Frontend | React 19, Vite, React Flow, Dagre, Mermaid, Axios |
| Backend  | Python 3.12, FastAPI, SQLAlchemy 2, Pydantic 2, bcrypt, PyJWT |
| Database | SQLite (local development) or PostgreSQL (Docker) |
| Tests    | pytest (22 API tests, including real execution of the generated SQL) |

## Project structure

```
backend/
├── main.py           # FastAPI app: CORS, error handlers, routers
├── database.py       # database connection (SQLite or PostgreSQL)
├── models.py         # SQLAlchemy models: users, schemas, tables, fields, relations
├── schemas.py        # Pydantic validation of requests and responses
├── security.py       # password hashing and JWT tokens
├── access.py         # ownership checks ("does this object belong to me?")
├── sql_export.py     # SQL generation for 3 dialects
├── diagram.py        # Mermaid ER diagram generation
├── routers/          # API routes: auth, schemas, tables, fields, relations
└── tests/            # pytest test suite
frontend/
├── index.html
├── vite.config.mjs
└── src/
    ├── api.js        # all calls to the backend
    ├── session.js    # JWT storage and axios interceptors
    ├── pages/        # Auth, Home, Profile, EML diagram
    └── components/   # editor: tables, fields, relations, DSD, SQL export
```

## Getting started

### Requirements
- Python 3.12
- Node.js 20 or newer

### 1. Backend

```bash
cd backend
python -m venv venv
venv\Scripts\activate          # Windows  (macOS / Linux: source venv/bin/activate)
pip install -r requirements.txt
```

Create a `backend/.env` file with a secret key used to sign login tokens:

```
SECRET_KEY=<a long random string>
```

You can generate one with `python -c "import secrets; print(secrets.token_hex(32))"`.

Start the API:

```bash
uvicorn main:app --reload
```

The API runs on http://localhost:8000 and its interactive documentation on http://localhost:8000/docs.
By default it uses a local SQLite file (`sqldzigner.db`); set `DATABASE_URL` to use PostgreSQL.

### 2. Frontend

```bash
cd frontend
npm install
npm start
```

The application opens on http://localhost:3000.
To use another backend address, create `frontend/.env` with `VITE_API_URL=http://...`.

### Run with Docker (optional)

```bash
docker compose up --build
```

This starts PostgreSQL, the backend and the frontend; open http://localhost:3000.

## Tests

```bash
cd backend
pip install -r requirements-dev.txt
pytest -v
```

The tests use a temporary database. They cover authentication, isolation between users,
validation, cascade deletion, the ER diagram and the SQL export — the generated SQLite script
is actually executed to make sure it is valid.

## How relationships work

A relation goes **from the referenced field** (the "one" side, usually a primary key)
**to the foreign key** (the "many" side):

```
author.id  ──1:N──▶  book.author_id
```

In the SQL export this becomes:

```sql
ALTER TABLE "book" ADD CONSTRAINT "fk_book_author_id"
    FOREIGN KEY ("author_id") REFERENCES "author" ("id");
```

A many-to-many relation (`book.id ◀──N:N──▶ category.id`) generates a junction table
`book_category (book_id, category_id)` with a composite primary key.

## Roadmap

- Import an existing SQL script as a schema
- Duplicate a schema
- Create relations by dragging between fields in the diagram
- Database migrations with Alembic
- Frontend tests and online deployment

## Credits

Based on the original [SqlDzigner](https://github.com/ErezPollak/SqlDzigner) project,
fully refactored by Simon Bloch.

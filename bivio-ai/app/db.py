"""Postgres access (psycopg 3 + pgvector).

Node/Prisma owns the schema and migrations. This service only reads the
tables it needs and writes to the AI-owned ones (match_scores, ai_embeddings,
ai_jobs, ai_usage), always with plain SQL, so there is one source of truth for
the schema.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

# Query parameters libpq understands. Prisma-only ones (schema=, pgbouncer=,
# connection_limit=, pool_timeout=) would make psycopg refuse the URL.
_LIBPQ_PARAMS = {
    "sslmode", "sslrootcert", "sslcert", "sslkey", "channel_binding",
    "connect_timeout", "application_name", "options", "target_session_attrs",
}


def normalize_database_url(url: str) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k in _LIBPQ_PARAMS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _configure(conn: psycopg.Connection) -> None:
    register_vector(conn)
    # Prisma stores TIMESTAMP(3) without time zone, in UTC.
    conn.execute("SET TIME ZONE 'UTC'")


_pool: ConnectionPool | None = None


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            normalize_database_url(get_settings().database_url),
            min_size=1,
            max_size=6,
            # prepare_threshold=None: no server-side prepared statements, so the
            # service also works behind a transaction-mode pooler (Neon -pooler).
            # autocommit: plain reads don't hold transactions open; every write
            # is wrapped in an explicit `with conn.transaction():` block.
            kwargs={"row_factory": dict_row, "prepare_threshold": None, "autocommit": True},
            configure=_configure,
            open=True,
        )
    return _pool


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    with get_pool().connection() as conn:
        yield conn


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None

"""PostgreSQL connection, SQLAlchemy engine, and session lifecycle management."""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager
from urllib.parse import quote_plus, unquote

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker


def normalize_database_url(raw_url: str) -> str:
    """Normalize a database URL so passwords with unencoded '@' parse cleanly.

    Standard URL parsers split authority at the first '@'. If a local password
    contains an unencoded '@' (e.g. 'user:p@ss@localhost:5434/db'), splitting on
    the rightmost '@' in the authority isolates userinfo from host:port without
    mutating or logging credentials.
    """
    scheme_sep = "://"
    if scheme_sep not in raw_url:
        return raw_url

    scheme, rest = raw_url.split(scheme_sep, 1)
    if "/" in rest:
        authority, path = rest.split("/", 1)
        path = f"/{path}"
    else:
        authority, path = rest, ""

    if "@" in authority:
        userinfo, hostport = authority.rsplit("@", 1)
        if ":" in userinfo:
            user, password = userinfo.split(":", 1)
            if any(ch in password for ch in ("@", ":", "/", "?", "#", " ")):
                userinfo = f"{user}:{quote_plus(unquote(password))}"
        authority = f"{userinfo}@{hostport}"

    return f"{scheme}{scheme_sep}{authority}{path}"


def get_database_url() -> str:
    """Load DATABASE_URL from .env/environment and validate it is present."""
    load_dotenv(override=False)
    raw_url = os.getenv("DATABASE_URL")
    if not raw_url:
        raise RuntimeError(
            "DATABASE_URL is not set. Configure it in .env or the environment."
        )
    return normalize_database_url(raw_url.strip())


def build_engine(database_url: str | None = None, *, echo: bool = False) -> Engine:
    """Create a configured SQLAlchemy Engine with pre-ping health checks."""
    url = normalize_database_url(database_url) if database_url else get_database_url()
    return create_engine(
        url,
        echo=echo,
        pool_pre_ping=True,
        future=True,
    )


def build_session_factory(bind_engine: Engine) -> sessionmaker[Session]:
    """Create a reusable SQLAlchemy sessionmaker bound to the given engine."""
    return sessionmaker(
        bind=bind_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


# Lazily initialized module singletons so importing models without .env remains safe.
_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """Return the shared application Engine, initializing it on first call."""
    global _engine
    if _engine is None:
        _engine = build_engine()
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the shared sessionmaker, initializing it on first call."""
    global _session_factory
    if _session_factory is None:
        _session_factory = build_session_factory(get_engine())
    return _session_factory


def get_db() -> Generator[Session, None, None]:
    """Yield a database session for dependency injection (e.g., FastAPI Depends)."""
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Provide a transactional scope around a series of database operations."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def verify_database_connection(target_engine: Engine | None = None) -> int:
    """Execute SELECT 1 against PostgreSQL to verify live connectivity."""
    active_engine = target_engine or get_engine()
    with active_engine.connect() as conn:
        result = conn.execute(text("SELECT 1")).scalar_one()
    return int(result)

import os
import re
from pathlib import Path
from typing import AsyncGenerator
from urllib.parse import quote_plus
from dotenv import load_dotenv
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

# Carrega o .env da raiz do repositório (S05/.env) se existir (desenvolvimento local)
ROOT_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=ROOT_ENV_PATH)

APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"
ALLOW_SQLITE_FALLBACK = os.getenv(
    "ALLOW_SQLITE_FALLBACK",
    "false" if IS_PRODUCTION else "true",
).strip().lower() in ("1", "true", "yes", "on")


def _build_database_url() -> str:
    explicit_url = os.getenv("DATABASE_URL", "").strip()
    if explicit_url:
        return explicit_url

    pg_user = os.getenv("POSTGRES_USER", "").strip()
    pg_password = os.getenv("POSTGRES_PASSWORD", "")
    pg_db = os.getenv("POSTGRES_DB", "").strip()
    pg_host = os.getenv("POSTGRES_HOST", "postgres" if IS_PRODUCTION else "localhost").strip()
    pg_port = os.getenv("POSTGRES_PORT", "5432").strip()

    if pg_user and pg_db:
        if IS_PRODUCTION and not pg_password:
            raise RuntimeError(
                "POSTGRES_PASSWORD não configurada. Defina DATABASE_URL ou POSTGRES_PASSWORD em produção."
            )
        user_enc = quote_plus(pg_user)
        pass_enc = quote_plus(pg_password)
        return f"postgresql+asyncpg://{user_enc}:{pass_enc}@{pg_host}:{pg_port}/{pg_db}"

    if IS_PRODUCTION:
        raise RuntimeError(
            "Configuração do PostgreSQL ausente. Defina DATABASE_URL ou POSTGRES_USER, "
            "POSTGRES_PASSWORD, POSTGRES_DB, POSTGRES_HOST e POSTGRES_PORT."
        )

    return "postgresql+asyncpg://postgres:postgres@localhost:5432/inatel"


DATABASE_URL = _build_database_url()
FALLBACK_SQLITE_PATH = Path(__file__).resolve().parent / "inatel_local.db"
FALLBACK_SQLITE_URL = f"sqlite+aiosqlite:///{FALLBACK_SQLITE_PATH.as_posix()}"


class Base(DeclarativeBase):
    pass


engine: AsyncEngine | None = None
SessionLocal: async_sessionmaker[AsyncSession] | None = None
active_db_mode: str = "uninitialized"


async def _ensure_schema_migrations(conn: AsyncConnection) -> None:
    """Garante que bancos já criados anteriormente recebam novas colunas acadêmicas, autenticação e notícias."""

    def get_existing_schema(sync_conn) -> tuple[dict[str, set[str]], str]:
        insp = inspect(sync_conn)
        result: dict[str, set[str]] = {}
        matricula_type = ""
        for tbl in ("usuarios", "aulas", "noticias"):
            if insp.has_table(tbl):
                cols = insp.get_columns(tbl)
                result[tbl] = {c["name"] for c in cols}
                if tbl == "usuarios":
                    for c in cols:
                        if c["name"] == "matricula":
                            matricula_type = str(c.get("type", "")).lower()
        return result, matricula_type

    existing, matricula_type = await conn.run_sync(get_existing_schema)

    if "usuarios" in existing:
        u_cols = existing["usuarios"]
        if "senha_hash" not in u_cols:
            await conn.execute(
                text("ALTER TABLE usuarios ADD COLUMN senha_hash VARCHAR(255) NOT NULL DEFAULT ''")
            )
        if "crs" not in u_cols:
            if "ira" in u_cols:
                await conn.execute(text("ALTER TABLE usuarios RENAME COLUMN ira TO crs"))
            else:
                await conn.execute(
                    text("ALTER TABLE usuarios ADD COLUMN crs FLOAT NOT NULL DEFAULT 84.5")
                )
        adicionou_ac = False
        if "horas_ac" not in u_cols:
            await conn.execute(
                text("ALTER TABLE usuarios ADD COLUMN horas_ac INTEGER NOT NULL DEFAULT 112")
            )
            adicionou_ac = True
        if "meta_ac" not in u_cols:
            await conn.execute(
                text("ALTER TABLE usuarios ADD COLUMN meta_ac INTEGER NOT NULL DEFAULT 160")
            )
        if "horas_cp" not in u_cols:
            await conn.execute(
                text("ALTER TABLE usuarios ADD COLUMN horas_cp INTEGER NOT NULL DEFAULT 28")
            )
        if "meta_cp" not in u_cols:
            await conn.execute(
                text("ALTER TABLE usuarios ADD COLUMN meta_cp INTEGER NOT NULL DEFAULT 40")
            )
        if "horas_trilha" not in u_cols:
            await conn.execute(
                text("ALTER TABLE usuarios ADD COLUMN horas_trilha INTEGER NOT NULL DEFAULT 80")
            )
        if "meta_trilha" not in u_cols:
            await conn.execute(
                text("ALTER TABLE usuarios ADD COLUMN meta_trilha INTEGER NOT NULL DEFAULT 120")
            )
        if adicionou_ac:
            await conn.execute(
                text("UPDATE usuarios SET horas_ac = horas_complementares, meta_ac = meta_horas")
            )

        # Normaliza matrículas legadas (ex: 'GES-2048' -> 2048) para inteiro entre 0 e 999999
        res_mats = await conn.execute(text("SELECT id, matricula FROM usuarios ORDER BY id ASC"))
        usados: set[int] = set()
        ajustes: list[tuple[int, int]] = []
        for row_id, raw_mat in res_mats.fetchall():
            texto_mat = str(raw_mat or "").strip()
            digitos = re.sub(r"\D", "", texto_mat)
            num = int(digitos[:6]) if digitos else int(row_id)
            num = max(0, min(999999, num))
            while num in usados:
                num = (num + 1) % 1000000
            usados.add(num)
            if not isinstance(raw_mat, int) or raw_mat != num:
                ajustes.append((int(row_id), num))

        for uid, novo_num in ajustes:
            await conn.execute(
                text("UPDATE usuarios SET matricula = :mat WHERE id = :uid"),
                {"mat": novo_num, "uid": uid},
            )

        if conn.dialect.name == "postgresql" and "int" not in matricula_type:
            await conn.execute(
                text("ALTER TABLE usuarios ALTER COLUMN matricula TYPE INTEGER USING matricula::integer")
            )

    if "aulas" in existing:
        a_cols = existing["aulas"]
        if "usuario_id" not in a_cols:
            await conn.execute(text("ALTER TABLE aulas ADD COLUMN usuario_id INTEGER"))
        if "turma" not in a_cols:
            await conn.execute(
                text("ALTER TABLE aulas ADD COLUMN turma VARCHAR(30) NOT NULL DEFAULT 'A'")
            )
        if "avaliacoes_json" not in a_cols:
            await conn.execute(
                text("ALTER TABLE aulas ADD COLUMN avaliacoes_json TEXT NOT NULL DEFAULT '[]'")
            )

    if "noticias" in existing:
        if "url_original" not in existing["noticias"]:
            await conn.execute(
                text("ALTER TABLE noticias ADD COLUMN url_original VARCHAR(600) DEFAULT ''")
            )
        if "fonte_nome" not in existing["noticias"]:
            await conn.execute(
                text("ALTER TABLE noticias ADD COLUMN fonte_nome VARCHAR(120) DEFAULT ''")
            )


async def init_database() -> str:
    """
    Conecta e cria/atualiza as tabelas no PostgreSQL configurado via variáveis de ambiente.
    Em produção (APP_ENV=production ou ALLOW_SQLITE_FALLBACK=false), jamais usa SQLite como
    fallback silencioso: se o PostgreSQL não estiver disponível, a inicialização falha claramente.
    """
    global engine, SessionLocal, active_db_mode

    import models  # noqa: F401

    connect_args = {}
    if DATABASE_URL.startswith("postgresql+asyncpg"):
        connect_args = {"timeout": 10.0 if IS_PRODUCTION else 2.5}
    elif IS_PRODUCTION or not ALLOW_SQLITE_FALLBACK:
        raise RuntimeError(
            "DATABASE_URL inválida para produção. Utilize PostgreSQL com driver assíncrono "
            "(postgresql+asyncpg://...)."
        )

    try:
        pg_engine = create_async_engine(
            DATABASE_URL,
            echo=False,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        async with pg_engine.begin() as conn:
            if conn.dialect.name == "postgresql":
                # Evita condição de corrida em inicializações simultâneas de DDL/migrações
                await conn.execute(text("SELECT pg_advisory_xact_lock(5052026)"))
            await conn.run_sync(Base.metadata.create_all)
            await _ensure_schema_migrations(conn)

        engine = pg_engine
        SessionLocal = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        active_db_mode = "postgresql"
        print("[DB] Conectado com sucesso ao PostgreSQL!")
    except Exception as exc:
        if not ALLOW_SQLITE_FALLBACK:
            print(
                f"[DB] ERRO FATAL: Falha ao conectar ao PostgreSQL em "
                f"{_get_safe_db_target()} ({exc.__class__.__name__}: {exc}). "
                "Fallback para SQLite está desabilitado."
            )
            raise RuntimeError(
                f"PostgreSQL indisponível em {_get_safe_db_target()}: {exc}"
            ) from exc

        print(
            f"[DB] Aviso: PostgreSQL indisponível ({exc.__class__.__name__}). "
            f"Usando banco local de fallback ({FALLBACK_SQLITE_PATH.name}) para testes locais."
        )
        sqlite_engine = create_async_engine(
            FALLBACK_SQLITE_URL,
            echo=False,
        )
        async with sqlite_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await _ensure_schema_migrations(conn)

        engine = sqlite_engine
        SessionLocal = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        active_db_mode = "sqlite-fallback"

    return active_db_mode


def _get_safe_db_target() -> str:
    return DATABASE_URL.split("@")[-1] if "@" in DATABASE_URL else DATABASE_URL


async def check_database_connection() -> bool:
    if engine is None:
        return False
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def close_database() -> None:
    global engine
    if engine is not None:
        await engine.dispose()


def get_db_status() -> dict:
    return {
        "mode": active_db_mode,
        "configured_postgres": _get_safe_db_target(),
    }


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    if SessionLocal is None:
        await init_database()
    assert SessionLocal is not None
    async with SessionLocal() as session:
        yield session

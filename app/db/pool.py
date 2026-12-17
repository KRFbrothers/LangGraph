"""Supabase Postgres se connection pool.

Checkpointer (har chat ki short-term yaad) aur Store (long-term yaad)
dono isi ek pool ko share karte hain.
"""

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import Settings


def make_pool(settings: Settings) -> AsyncConnectionPool:
    schema = settings.db_schema

    async def configure(conn: AsyncConnection) -> None:
        # Har connection hamare apne schema mein kaam kare, "public" mein nahi.
        # Supabase "public" schema ko apni REST API par khol deta hai,
        # isliye agent ka data alag schema mein rakhna safe hai.
        # "extensions" schema mein Supabase pgvector rakhta hai (vector type
        # aur <=> operator ke liye chahiye). Naye tables phir bhi pehle schema
        # (langgraph) mein hi bante hain.
        await conn.execute(
            sql.SQL("SET search_path TO {}, extensions, public").format(sql.Identifier(schema))
        )

    return AsyncConnectionPool(
        conninfo=settings.database_url.get_secret_value(),
        min_size=1,
        max_size=settings.db_pool_max_size,
        open=False,
        configure=configure,
        # Dene se pehle connection check karo. Cloud Run idle hone par ya Supabase
        # pooler ke band karne par purana connection toot jaata hai; bina check ke
        # wahi toota connection milta aur request error deti.
        check=AsyncConnectionPool.check_connection,
        kwargs={
            "autocommit": True,  # LangGraph Postgres saver ko yahi chahiye
            "prepare_threshold": 0,  # pooler ke saath prepared statements band
            "row_factory": dict_row,
        },
    )


async def ensure_schema(pool: AsyncConnectionPool, schema: str) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema))
        )

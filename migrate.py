"""Sets up and upgrades the database.
Fresh database: applies schema.sql once. After that, applies any migrations/NNNN_name.sql not yet applied.
Run:  DATABASE_URL=postgresql://... python migrate.py
RULE: once you are live, never edit schema.sql for a live database. Add a new numbered file in migrations/.
"""
import asyncio, os, pathlib
import asyncpg

async def main():
    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    await conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
    here = pathlib.Path(__file__).parent
    if not await conn.fetchval("SELECT to_regclass('public.orders') IS NOT NULL"):
        await conn.execute((here / "schema.sql").read_text())
        await conn.execute("INSERT INTO schema_migrations (name) VALUES ('0000_baseline')")
        print("Applied baseline schema.")
    done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
    mdir = here / "migrations"
    for f in sorted(mdir.glob("*.sql")) if mdir.exists() else []:
        if f.stem in done:
            continue
        async with conn.transaction():
            await conn.execute(f.read_text())
            await conn.execute("INSERT INTO schema_migrations (name) VALUES ($1)", f.stem)
        print("Applied", f.name)
    print("Database is up to date.")
    await conn.close()

asyncio.run(main())

"""The migrations make exactly the tables the program expects."""

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from gateway.db import Base, Database


async def test_the_migrated_database_matches_the_models(database_url):
    db = Database(database_url)
    async with db.engine.connect() as connection:
        differences = await connection.run_sync(
            lambda c: compare_metadata(MigrationContext.configure(c), Base.metadata)
        )
    await db.close()
    assert differences == []

from pathlib import Path

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker

from database.models import Base


DB_PATH = Path("database") / "bot.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

engine = create_async_engine(
    f"sqlite+aiosqlite:///{DB_PATH}",
    echo=False,
    future=True,
    # Журнал и worker работают параллельно: каждой транзакции нужно своё
    # соединение, а не общий StaticPool с взаимными commit/rollback.
    connect_args={"timeout": 15},
)

async_session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def init_db():
    async with engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        await conn.run_sync(Base.metadata.create_all)
        columns = await conn.exec_driver_sql("PRAGMA table_info(activists)")
        names = {row[1] for row in columns}
        if "faculty" not in names:
            await conn.exec_driver_sql("ALTER TABLE activists ADD COLUMN faculty VARCHAR(16)")
        if "education" not in names:
            await conn.exec_driver_sql("ALTER TABLE activists ADD COLUMN education JSON")
        admins = await conn.exec_driver_sql("PRAGMA table_info(bot_admins)")
        admin_columns = {row[1] for row in admins}
        if admin_columns and "game_mute" not in admin_columns:
            await conn.exec_driver_sql(
                "ALTER TABLE bot_admins ADD COLUMN game_mute BOOLEAN NOT NULL DEFAULT 0"
            )


async def close_db():
    await engine.dispose()

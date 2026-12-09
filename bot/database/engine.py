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


async def close_db():
    await engine.dispose()

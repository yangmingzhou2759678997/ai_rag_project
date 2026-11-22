from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from config import settings


# 根据独立的数据库配置创建连接地址。
# 使用 URL.create 可以正确处理数据库密码中的特殊字符。
database_url = URL.create(
    drivername="postgresql+asyncpg",
    username=settings.db_user,
    password=settings.db_password,
    host=settings.db_host,
    port=settings.db_port,
    database=settings.db_name,
)


# 创建异步数据库引擎
async_engine = create_async_engine(
    database_url,
    pool_pre_ping=True,
    isolation_level="READ COMMITTED",
    echo=False,
)


# 创建异步会话工厂
AsyncSessionLocal = async_sessionmaker(
    async_engine,
    expire_on_commit=False,
)


# SQLAlchemy 基础模型类
class Base(DeclarativeBase):
    pass


# FastAPI 数据库依赖
async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session


# FastAPI 生命周期管理
@asynccontextmanager
async def lifespan(app: FastAPI):
    import models

    # 应用启动时自动创建还不存在的数据表
    async with async_engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

    yield

    # 应用停止时释放数据库连接
    await async_engine.dispose()
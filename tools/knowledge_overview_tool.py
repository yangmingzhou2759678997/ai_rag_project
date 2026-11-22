import json

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from services import knowledge_service
from utils.logger import logger


async def get_knowledge_base_overview(db: AsyncSession, user_id: int) -> str:
    """汇总当前用户的知识库文件和 Chunk 数量。"""
    try:
        owns_transaction = not db.in_transaction()
        try:
            # 只读查询不应触发调用方待写入的数据。
            with db.no_autoflush:
                files = await knowledge_service.get_knowledge_file_list(db, user_id=user_id)
        finally:
            # 只结束本次查询开启的事务，已有事务由调用方管理。
            if owns_transaction:
                with anyio.CancelScope(shield=True):
                    await db.rollback()

        return json.dumps({
            "status": "success" if files else "empty",
            "total_files": len(files),
            "total_chunks": sum(file["chunk_count"] for file in files),
            "files": files,
        }, ensure_ascii=False)
    except Exception as error:
        logger.warning(" [知识库概览] 读取失败：{}", type(error).__name__)
        return json.dumps({
            "status": "error",
            "message": "暂时无法读取当前用户的知识库概览。",
        }, ensure_ascii=False)

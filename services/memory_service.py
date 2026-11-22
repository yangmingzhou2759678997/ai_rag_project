from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from models import ChatMessage
from utils.logger import logger


# ==========================================
# 功能 1：保存聊天记录
# ==========================================
async def save_message(
    db: AsyncSession,
    user_id: int,
    session_id: str,
    role: str,
    content: str
):
    """
    保存一条聊天记录。
    用户消息和大模型回复都会通过这个函数写入数据库。
    """
    try:
        new_message = ChatMessage(
            user_id=user_id,
            session_id=session_id,
            role=role,
            content=content
        )

        db.add(new_message)
        await db.commit()

    except Exception as e:
        await db.rollback()
        logger.error(
            f" 保存聊天记录失败 | 用户ID: {user_id} | "
            f"会话ID: {session_id} | 错误: {e}"
        )
        raise


# ==========================================
# 功能 2：读取最近聊天记录
# ==========================================
async def get_chat_history(
    db: AsyncSession,
    user_id: int,
    session_id: str,
    window_size: int = 10
) -> list[dict]:
    """
    获取当前用户指定会话的最近聊天记录。

    查询时同时限制 user_id 和 session_id，
    防止不同用户之间读取到彼此的聊天记录。
    """
    try:
        stmt = (
            select(ChatMessage.role, ChatMessage.content)
            .where(ChatMessage.user_id == user_id)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.desc())
            .limit(window_size)
        )

        result = await db.execute(stmt)
        recent_messages = [
            {"role": role, "content": content}
            for role, content in result.all()
        ]

    except Exception as e:
        await db.rollback()
        logger.error(
            f" 拉取历史记录失败 | 用户ID: {user_id} | "
            f"会话ID: {session_id} | 错误: {e}"
        )
        return []

    # 已经取出普通字段，释放连接再进行问题重写。
    await db.rollback()
    recent_messages.reverse()
    return recent_messages


# ==========================================
# 功能 3：获取用户的历史会话列表
# ==========================================
async def get_user_sessions(
    db: AsyncSession,
    user_id: int
) -> list[str]:
    """
    获取指定用户的历史会话ID列表，
    最近使用的会话排在前面。
    """
    try:
        stmt = (
            select(ChatMessage.session_id)
            .where(ChatMessage.user_id == user_id)
            .order_by(ChatMessage.created_at.desc())
        )

        result = await db.execute(stmt)
        all_session_ids = list(result.scalars().all())

    except Exception as e:
        await db.rollback()
        logger.error(
            f" 拉取会话列表失败 | 用户ID: {user_id} | 错误: {e}"
        )
        return []

    await db.rollback()
    session_ids = []
    seen = set()
    for session_id in all_session_ids:
        if session_id not in seen:
            seen.add(session_id)
            session_ids.append(session_id)
    return session_ids


# ==========================================
# 功能 4：删除指定用户的指定会话
# ==========================================
async def delete_session(
    db: AsyncSession,
    session_id: str,
    user_id: int
):
    """
    删除指定用户指定会话中的全部聊天记录。
    """
    try:
        stmt = (
            delete(ChatMessage)
            .where(ChatMessage.user_id == user_id)
            .where(ChatMessage.session_id == session_id)
        )

        await db.execute(stmt)
        await db.commit()

        logger.info(
            f" [内存服务] 删除会话成功 | "
            f"用户ID: {user_id} | 会话ID: {session_id}"
        )

    except Exception as e:
        await db.rollback()

        logger.error(
            f" 删除会话失败 | 用户ID: {user_id} | "
            f"会话ID: {session_id} | 错误: {e}"
        )

        raise

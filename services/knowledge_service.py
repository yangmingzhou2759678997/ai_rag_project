# 文件路径: services/knowledge_service.py
import os

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from config import settings
from models import Document
from tools.rag_tool import get_text_embedding
from utils.document_parser import parse_document
from utils.logger import logger
from utils.search_terms import split_search_terms
from utils.text_splitter import split_document


async def _lock_knowledge_file(db: AsyncSession, user_id: int, file_name: str):
    """同一用户的同名文件操作串行执行，提交或回滚时释放锁。"""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:user_id, hashtext(:file_name))"),
        {"user_id": user_id, "file_name": file_name},
    )


# ==========================================
# 功能 1：查找同名文件对应的旧知识片段
# ==========================================
async def get_same_file_documents(db: AsyncSession, file_name: str, user_id: int):
    """按用户及规范文件名查找片段，只加载删除所需主键。"""
    stmt = (
        select(Document)
        .options(load_only(Document.id, raiseload=True))
        .where(
            Document.user_id == user_id,
            Document.metadata_info["source"].astext == file_name,
        )
    )
    result = await db.execute(stmt)
    return result.scalars().all()


# ==========================================
# 功能 2：上传文件并写入向量数据库
# ==========================================
async def save_knowledge_file(db: AsyncSession, file_name: str, file_content: bytes, user_id: int):
    """完成文档解析、分流切分、向量化和数据库写入。"""
    safe_file_name = os.path.basename(file_name)
    file_extension = os.path.splitext(safe_file_name)[1].lower().replace(".", "")
    allowed_extensions = []

    for item in settings.allowed_extensions.split(","):
        allowed_extensions.append(item.strip().lower())

    # 第一步：校验文件类型
    if file_extension not in allowed_extensions:
        raise ValueError(f"不支持.{file_extension}文件，只允许上传：{', '.join(allowed_extensions)}")

    # 第二步：校验文件大小
    if len(file_content) > settings.max_upload_size:
        max_size_mb = settings.max_upload_size // 1024 // 1024
        raise ValueError(f"文件大小不能超过{max_size_mb}MB")

    # 第三步：按文档顺序提取正文和表格
    elements = parse_document(safe_file_name, file_content)

    # 第四步：按元素类型切分，保留每块的来源信息
    chunks = split_document(elements, settings.chunk_size, settings.chunk_overlap)

    if not chunks:
        raise ValueError("文件切分后没有生成有效文本片段")

    try:
        # 第五步：先完成全部向量化，避免等待外部服务时持锁
        embedding_vectors = []
        for index, chunk in enumerate(chunks, 1):
            logger.info(f" [知识库服务] 正在处理文件 {safe_file_name} | 片段 {index}/{len(chunks)}")
            embedding_vectors.append(await get_text_embedding(chunk["content"]))
            metadata = chunk["metadata"]
            search_text = chunk["content"]
            section = metadata.get("section_path")
            if section and not search_text.startswith(section + "\n"):
                search_text = f"{section}\n{search_text}"
            metadata["search_terms"] = " ".join(split_search_terms(search_text))

        # 第六步：锁内重新查询，READ COMMITTED 下可见上一个持锁者的提交
        await _lock_knowledge_file(db, user_id, safe_file_name)
        old_documents = await get_same_file_documents(db, safe_file_name, user_id=user_id)
        for old_document in old_documents:
            await db.delete(old_document)

        # 第七步：写入当前用户的完整新版本
        for chunk, embedding_vector in zip(chunks, embedding_vectors):
            metadata_info = chunk["metadata"].copy()
            metadata_info["source"] = safe_file_name
            metadata_info["file_type"] = file_extension
            new_document = Document(
                user_id=user_id, content=chunk["content"], embedding=embedding_vector, metadata_info=metadata_info
            )
            db.add(new_document)

        # 第八步：统一提交并释放事务锁
        await db.commit()
        logger.info(f" [知识库服务] 文件 {safe_file_name} 写入完成，共 {len(chunks)} 个片段")

        return {
            "file_name": safe_file_name,
            "file_type": file_extension,
            "chunk_count": len(chunks)
        }
    except Exception as error:
        await db.rollback()
        logger.error(" [知识库服务] 文件写入失败：{}", type(error).__name__)
        raise


# ==========================================
# 功能 3：查看知识库文件列表
# ==========================================
async def get_knowledge_file_list(db: AsyncSession, user_id: int):
    """根据metadata_info统计当前用户的文件和片段数量。"""
    stmt = select(Document.metadata_info).where(Document.user_id == user_id)
    result = await db.execute(stmt)
    all_metadata = result.scalars().all()
    file_dict = {}

    for metadata_info in all_metadata:
        metadata = metadata_info or {}
        source = metadata.get("source", "未知来源")
        file_name = os.path.basename(source)
        file_type = metadata.get("file_type", "txt")

        if file_name not in file_dict:
            file_dict[file_name] = {
                "file_name": file_name,
                "file_type": file_type,
                "chunk_count": 0
            }

        file_dict[file_name]["chunk_count"] += 1

    return list(file_dict.values())


# ==========================================
# 功能 4：删除指定知识库文件
# ==========================================
async def delete_knowledge_file(db: AsyncSession, file_name: str, user_id: int):
    """根据文件名删除该文件对应的全部知识片段。"""
    safe_file_name = os.path.basename(file_name)

    try:
        await _lock_knowledge_file(db, user_id, safe_file_name)
        same_file_documents = await get_same_file_documents(db, safe_file_name, user_id=user_id)

        for document in same_file_documents:
            await db.delete(document)

        await db.commit()
        logger.info(f" [知识库服务] 删除文件 {safe_file_name}，共删除 {len(same_file_documents)} 个片段")
        return len(same_file_documents)
    except Exception as error:
        await db.rollback()
        logger.error(" [知识库服务] 删除文件失败：{}", type(error).__name__)
        raise

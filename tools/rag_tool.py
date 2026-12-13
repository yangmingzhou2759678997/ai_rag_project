# 文件路径: tools/rag_tool.py
import os
import httpx
import anyio
from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from clients.llm_client import llm_client
from config import settings
from models import DOCUMENT_SEARCH_VECTOR, Document
from utils.logger import logger
from utils.search_terms import split_search_terms


async def get_text_embedding(text: str) -> list[float]:
    """调用云端大模型，将文本转换为向量"""
    try:
        response = await llm_client.embeddings.create(
            model=settings.embedding_model,
            input=text
        )
        return response.data[0].embedding
    except Exception as e:
        logger.error(" 向量化转换失败：{}", type(e).__name__)
        raise


def build_rerank_documents(recall_items: list[dict]) -> list[str]:
    """为短 Markdown 片段补充同文件首块的一级标题，仅用于精排。"""
    titles = {}
    for item in recall_items:
        if item["chunk_index"] == 0 and item["source"].lower().endswith(".md"):
            first_line = item["content"].partition("\n")[0].strip()
            if first_line.startswith("# "):
                titles[item["source"]] = first_line

    documents = []
    for item in recall_items:
        content = item["content"]
        title = titles.get(item["source"])
        if title and item["chunk_index"] != 0 and len(title) + 1 + len(content) <= 350:
            content = f"{title}\n{content}"
        documents.append(content[:350])
    return documents


def format_reference(item):
    source = f"【来源文件：{item['source']}】"
    if item.get("page_number"):
        source += f"【第{item['page_number']}页】"
    if item.get("sheet_name"):
        source += f"【工作表：{item['sheet_name']}】"
    return f"{source}\n{item['content']}"


def fuse_rankings(dense_rows, keyword_rows):
    """用 Chunk 主键去重，对两路从 1 开始的排名累加 RRF。"""
    scores = {}
    rows = {}
    for results in (dense_rows, keyword_rows):
        for rank, row in enumerate(results, start=1):
            chunk_id = row[0]
            rows[chunk_id] = row
            if chunk_id not in scores:
                scores[chunk_id] = 0.0
            scores[chunk_id] += 1 / (60 + rank)

    # 同分时保留首次出现的先后顺序，向量结果先进入字典。
    ranked_ids = sorted(rows, key=scores.get, reverse=True)
    fused = []
    for chunk_id in ranked_ids:
        fused.append(rows[chunk_id])
    return fused


def _keyword_query(query):
    """按原顺序保留最多 32 个不同词。引号保护 OR 等英文词。"""
    terms = []
    for term in split_search_terms(query):
        if term not in terms:
            terms.append(term)
        if len(terms) == 32:
            break

    quoted_terms = []
    for term in terms:
        quoted_terms.append(f'"{term}"')
    return " OR ".join(quoted_terms)


async def recall_chunks(db: AsyncSession, query: str, user_id: int):
    """两路共享权限过滤，取完候选即释放只读事务。"""
    try:
        query_vector = await get_text_embedding(query)
    except Exception as error:
        logger.warning(" [RAG工具] 查询向量不可用：{}，本轮尝试关键词召回。", type(error).__name__)
        query_vector = None

    # 两路检索都从当前用户的文档中选取候选。
    base = select(Document.id, Document.content, Document.metadata_info)
    base = base.where(Document.user_id == user_id)
    dense_rows = []
    keyword_rows = []
    try:
        if query_vector is not None:
            distance = Document.embedding.cosine_distance(query_vector)
            dense_query = base.order_by(distance, Document.id).limit(settings.recall_top_k)
            result = await db.execute(dense_query)
            dense_rows = list(result.all())

        terms_query = _keyword_query(query)
        if terms_query:
            vector = literal_column(DOCUMENT_SEARCH_VECTOR)
            tsquery = func.websearch_to_tsquery(
                literal_column("'pg_catalog.simple'::regconfig"), terms_query
            )
            # PostgreSQL 用 @@ 判断是否命中，再按全文匹配分数从高到低排序。
            matches = vector.bool_op("@@")(tsquery)
            score = func.ts_rank_cd(vector, tsquery)
            keyword_query = base.where(matches).order_by(score.desc(), Document.id)
            result = await db.execute(keyword_query.limit(settings.recall_top_k))
            keyword_rows = list(result.all())
    finally:
        with anyio.CancelScope(shield=True):
            await db.rollback()

    if query_vector is None and not keyword_rows:
        raise RuntimeError("查询向量不可用且关键词无结果")
    fused = fuse_rankings(dense_rows, keyword_rows)
    logger.info(" [RAG工具] 向量候选 {} 条，关键词候选 {} 条，融合 {} 条",
                len(dense_rows), len(keyword_rows), len(fused))
    return fused[:settings.recall_top_k]


async def search_knowledge_base(db: AsyncSession, query: str, user_id: int) -> str:
    """两路召回、RRF 融合、Reranker 精排后返回正文和来源。"""
    try:
        recall_rows = await recall_chunks(db, query, user_id)
        if not recall_rows:
            return "未找到相关内部资料。"

        recall_items = []
        for _, content, metadata_info in recall_rows:
            metadata_info = metadata_info or {}
            source = metadata_info.get("source", "未知来源")
            source_file_name = os.path.basename(source)

            recall_items.append({
                "content": content,
                "source": source_file_name,
                "chunk_index": metadata_info.get("chunk_index", -1),
                "page_number": metadata_info.get("page_number"),
                "sheet_name": metadata_info.get("sheet_name"),
            })

        logger.info(f" [RAG工具] 粗排召回 {len(recall_items)} 条，开始重排...")

        for recall_rank, item in enumerate(recall_items, 1):
            logger.info(f" [RAG粗排] 排名 {recall_rank} | 来源：{item['source']} | chunk_index：{item['chunk_index']} | 正文前120字符：{item['content'][:120]}")

        # ==========================================
        # 3. Reranker精排
        # ==========================================
        try:
            safe_chunks = build_rerank_documents(recall_items)
            safe_query = query[:200]

            async with httpx.AsyncClient() as client:
                payload = {
                    "model": settings.reranker_model,
                    "query": safe_query,
                    "documents": safe_chunks,
                    "return_documents": True,
                    "top_n": settings.rerank_top_k
                }

                headers = {
                    "Authorization": f"Bearer {settings.reranker_api_key}",
                    "Content-Type": "application/json"
                }

                res = await client.post(
                    settings.reranker_api_url,
                    json=payload,
                    headers=headers,
                    timeout=4.0
                )

                res.raise_for_status()
                rerank_data = res.json()

            results = rerank_data.get("results", [])
            final_chunks = []

            for rerank_rank, item in enumerate(results, 1):
                result_index = item.get("index")
                log_item = None

                if isinstance(result_index, int) and 0 <= result_index < len(recall_items):
                    log_item = recall_items[result_index]

                if not log_item:
                    raise ValueError(f"Reranker返回无效index：{result_index}")

                log_source = log_item["source"] if log_item else "未知来源"
                log_chunk_index = log_item["chunk_index"] if log_item else -1
                log_content = log_item["content"][:120] if log_item else ""
                logger.info(f" [RAG精排] 排名 {rerank_rank} | 原始index：{result_index} | relevance_score：{item.get('relevance_score', 0)} | 来源：{log_source} | chunk_index：{log_chunk_index} | 正文前120字符：{log_content}")

            # ==========================================
            # 4. 根据重排结果找回原始正文和来源
            # ==========================================
            for item in results:
                relevance_score = item.get("relevance_score", 0)

                if relevance_score < settings.rerank_score_threshold:
                    continue

                selected_item = None
                result_index = item.get("index")

                if isinstance(result_index, int) and 0 <= result_index < len(recall_items):
                    selected_item = recall_items[result_index]

                if not selected_item:
                    raise ValueError(f"Reranker返回无效index：{result_index}")

                if selected_item:
                    final_chunks.append(format_reference(selected_item))

            # ==========================================
            # 5. 分数阈值过严时保留第一名
            # ==========================================
            if not final_chunks and results:
                highest_score = results[0].get("relevance_score", 0)

                logger.warning(
                    f" Reranker过滤太严苛 "
                    f"(最高分仅{highest_score:.3f}，低于阈值)，触发弹性兜底。"
                )

                first_result = results[0]
                first_item = None
                first_index = first_result.get("index")

                if isinstance(first_index, int) and 0 <= first_index < len(recall_items):
                    first_item = recall_items[first_index]

                if not first_item:
                    raise ValueError(f"Reranker返回无效index：{first_index}")

                if first_item:
                    final_chunks.append(format_reference(first_item))

            if not final_chunks:
                return "检索到的资料相关性过低，不予参考。"

            logger.info(f" [RAG工具] 精排完成，最终采纳了 {len(final_chunks)} 条资料。")
            return "\n\n".join(final_chunks)

        # ==========================================
        # 6. Reranker异常时降级返回粗排Top-3
        # ==========================================
        except httpx.TimeoutException:
            logger.warning(" [RAG防御矩阵] Reranker超时，降级返回粗排Top-3。")

            fallback_chunks = []

            for item in recall_items[:3]:
                fallback_chunks.append(format_reference(item))

            return "\n\n".join(fallback_chunks)

        except Exception as e:
            logger.warning(f" [RAG防御矩阵] Reranker发生异常：{e}，降级返回粗排Top-3。")

            fallback_chunks = []

            for item in recall_items[:3]:
                fallback_chunks.append(format_reference(item))

            return "\n\n".join(fallback_chunks)

    except Exception as e:
        logger.error(" [RAG工具] 检索失败：{}", type(e).__name__)
        if db.in_transaction():
            await db.rollback()
        return "内部知识库检索系统发生异常，暂无法提供资料。"

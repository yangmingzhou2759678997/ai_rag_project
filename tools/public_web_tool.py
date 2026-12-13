import asyncio
import json
from urllib.parse import urlsplit

import httpx

from config import settings
from utils.logger import logger


MAX_QUERY_LENGTH = 400


async def search_public_web(query: str) -> str:
    """调用 Tavily Search，返回公开来源的标题、链接和摘要。"""
    if not isinstance(query, str) or not query.strip():
        return json.dumps({"status": "error", "message": "公网搜索词必须是非空字符串。"}, ensure_ascii=False)

    query = query.strip()
    if len(query) > MAX_QUERY_LENGTH:
        return json.dumps({"status": "error", "message": "公网搜索词不能超过400字符。"}, ensure_ascii=False)

    results = []
    output = {"status": "error", "query": query, "results": results}
    api_key = settings.tavily_api_key.strip()
    if not api_key:
        output["message"] = "尚未配置 TAVILY_API_KEY。"
        return json.dumps(output, ensure_ascii=False)

    try:
        async with asyncio.timeout(10), httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "query": query,
                    "search_depth": "basic",
                    "max_results": 5,
                    "include_answer": False,
                    "include_raw_content": False,
                    "include_images": False,
                    "auto_parameters": False,
                },
            )
            response.raise_for_status()
            data = response.json()

        items = data.get("results") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("results 格式错误")

        for item in items:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            url = item.get("url")
            content = item.get("content")
            if not all(isinstance(value, str) and value.strip() for value in (title, url, content)):
                continue
            url = url.strip()
            # 仅保留可直接引用的 HTTP(S) 来源链接。
            if any(char.isspace() or ord(char) < 32 or char == "\\" for char in url):
                continue
            try:
                source = urlsplit(url)
                if source.scheme not in ("http", "https") or not source.hostname:
                    continue
                if source.username is not None or source.port == 0:
                    continue
            except ValueError:
                continue

            result = {"title": title.strip()[:200], "url": url, "content": content.strip()[:1000]}
            score = item.get("score")
            if type(score) in (int, float) and 0 <= score <= 1:
                result["score"] = score
            results.append(result)
            if len(results) == 5:
                break

        if items and not results:
            raise ValueError("results 中没有有效条目")
        output["status"] = "success" if results else "empty"

    except httpx.HTTPStatusError as error:
        status_code = error.response.status_code
        logger.warning(" [公网搜索] Tavily HTTP {}", status_code)
        if status_code in (401, 403):
            message = "Tavily 认证或权限校验失败。"
        elif status_code == 429:
            message = "Tavily 请求频率受限。"
        elif status_code >= 500:
            message = "Tavily 服务暂时不可用。"
        else:
            message = "Tavily 返回非成功状态。"
        output["http_status"] = status_code
        output["message"] = message
    except (httpx.TimeoutException, TimeoutError):
        logger.warning(" [公网搜索] Tavily 请求超时")
        output["message"] = "公网搜索超时。"
    except httpx.RequestError:
        logger.warning(" [公网搜索] Tavily 网络请求失败")
        output["message"] = "公网搜索网络请求失败。"
    except ValueError:
        logger.warning(" [公网搜索] Tavily 响应格式错误")
        output["message"] = "公网搜索响应格式错误。"

    return json.dumps(output, ensure_ascii=False)

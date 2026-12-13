import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import httpx
from fastapi import BackgroundTasks
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

with patch.dict(os.environ, {
    "OPENAI_API_KEY": "offline-placeholder",
    "OPENAI_BASE_URL": "https://model.invalid/v1",
    "CHAT_MODEL": "offline",
    "RERANKER_API_KEY": "offline-placeholder",
    "DB_HOST": "localhost",
    "DB_USER": "offline",
    "DB_PASSWORD": "offline-placeholder",
    "DB_NAME": "offline",
    "SECRET_KEY": "offline-placeholder",
    "AMAP_WEB_KEY": "offline-placeholder",
}):
    from clients import llm_client
    from models import Document
    from routers import chat, knowledge
    from services import agent_service
    from tools import public_web_tool, rag_tool


def tool_call(call_id, name, arguments):
    return SimpleNamespace(
        id=call_id, type="function",
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class AgentToolsTest(unittest.IsolatedAsyncioTestCase):
    async def test_no_tool_decision_stays_empty(self):
        for question in ("你好", "最新公开新闻是什么", "我上传了几个文件", "苏州天气",
                         "公司内部的发布审批流程是什么"):
            with self.subTest(question=question):
                message = SimpleNamespace(tool_calls=None)
                response = SimpleNamespace(choices=[SimpleNamespace(message=message)])
                with patch.object(llm_client.llm_client.chat.completions, "create",
                                  new=AsyncMock(return_value=response)) as create:
                    decision = await llm_client.get_llm_decision([
                        {"role": "user", "content": question}
                    ])
                self.assertIsNone(decision.tool_calls)
                create.assert_awaited_once()
                self.assertEqual(create.call_args.kwargs["tool_choice"], "auto")

    def test_public_schema_exposes_only_query(self):
        tools = {item["function"]["name"]: item["function"] for item in llm_client.agent_tools}
        self.assertIn("search_knowledge_base", tools)
        self.assertIn("get_realtime_weather", tools)
        params = tools["search_public_web"]["parameters"]
        self.assertEqual(set(params["properties"]), {"query"})
        self.assertEqual(params["required"], ["query"])
        self.assertFalse(params["additionalProperties"])

    def test_four_tools_and_empty_overview_schema(self):
        tools = {item["function"]["name"]: item["function"] for item in llm_client.agent_tools}
        self.assertEqual(len(llm_client.agent_tools), 4)
        self.assertEqual(set(tools), {
            "search_knowledge_base", "get_realtime_weather",
            "search_public_web", "get_knowledge_base_overview",
        })
        rag_params = tools["search_knowledge_base"]["parameters"]
        self.assertEqual(set(rag_params["properties"]), {"query"})
        self.assertFalse(rag_params["additionalProperties"])
        params = tools["get_knowledge_base_overview"]["parameters"]
        self.assertEqual(params["type"], "object")
        self.assertEqual(params["properties"], {})
        self.assertEqual(params["required"], [])
        self.assertFalse(params["additionalProperties"])

    async def test_dispatch_and_sse(self):
        calls = [
            tool_call("bad-json", "search_public_web", "{"),
            tool_call("bad-shape", "search_public_web", "[]"),
            tool_call("bad-arg", "search_public_web", '{"query":3}'),
            tool_call("bad-extra", "search_public_web", '{"query":"Python","max_results":99}'),
            tool_call("bad-weather", "get_realtime_weather", '{"city_name":3}'),
            tool_call("unknown", "unexpected", "{}"),
            tool_call("forged-owner", "search_knowledge_base", '{"query":"内部流程","user_id":99}'),
            tool_call("rag", "search_knowledge_base", '{"query":"云帆启动命令"}'),
            tool_call("rag-docx", "search_knowledge_base", '{"query":"表格DOCX的容器启动命令"}'),
            tool_call("rag-missing", "search_knowledge_base", '{}'),
            tool_call("private", "search_public_web", '{"query":"内部检索片段"}'),
            tool_call("punctuation", "search_public_web", '{"query":"Python 314"}'),
            tool_call("reordered", "search_public_web", '{"query":"3.14 Python"}'),
            tool_call("web", "search_public_web", '{"query":"Python 3.14　发布流程"}'),
            tool_call("duplicate", "search_public_web", '{"query":"Python 3.14"}'),
            tool_call("weather", "get_realtime_weather", '{"city_name":"苏州"}'),
            tool_call("overview-bad-id", "get_knowledge_base_overview", '{"user_id":99}'),
            tool_call("overview-bad-field", "get_knowledge_base_overview", '{"file_name":"other.pdf"}'),
            tool_call("overview-bad-json", "get_knowledge_base_overview", "{"),
            tool_call("overview-bad-shape", "get_knowledge_base_overview", "null"),
            tool_call("overview-array", "get_knowledge_base_overview", "[]"),
            tool_call("overview", "get_knowledge_base_overview", "{}"),
        ]
        request_query = "对比内部发布流程与公网 Python 3.14发布流程，并查苏州天气"
        rewritten_query = "补全后的内部发布流程比较与天气问题"
        requests = []

        def transport(request):
            requests.append(request)
            return httpx.Response(200, json={"results": [{
                "title": "Release", "url": "https://example.org/release", "content": "公开搜索片段",
            }]})

        async def stream():
            yield SimpleNamespace(choices=[
                SimpleNamespace(delta=SimpleNamespace(content="离线回答"), finish_reason="stop")
            ])

        db = MagicMock(spec=AsyncSession)
        db.in_transaction.return_value = False
        fresh_db = object()
        tasks = BackgroundTasks()
        client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
        with (
            patch.object(public_web_tool.httpx, "AsyncClient", return_value=client),
            patch.object(public_web_tool.settings, "tavily_api_key", "fake-offline-key"),
            patch.object(agent_service.memory_service, "get_chat_history",
                         new=AsyncMock(return_value=[])) as history,
            patch.object(agent_service.memory_service, "save_message", new=AsyncMock()) as save,
            patch.object(agent_service, "AsyncSessionLocal") as session,
            patch.object(agent_service, "rewrite_user_query_json_mode",
                         new=AsyncMock(return_value=rewritten_query)),
            patch.object(agent_service, "get_llm_decision",
                         new=AsyncMock(return_value=SimpleNamespace(tool_calls=calls))) as decision,
            patch.object(agent_service, "get_llm_stream_response",
                         new=AsyncMock(return_value=stream())) as generate,
            patch.object(agent_service, "search_knowledge_base",
                         new=AsyncMock(return_value="【来源文件：制度.md】内部检索片段")) as rag,
            patch.object(agent_service, "get_realtime_weather",
                         new=AsyncMock(return_value="天气结果")) as weather,
            patch.object(knowledge.knowledge_service, "get_knowledge_file_list",
                         new=AsyncMock(return_value=[])) as file_list,
        ):
            session.return_value.__aenter__.return_value = fresh_db
            sse = await agent_service.process_chat_request(db, 12, "session", request_query, tasks)
            events = [event async for event in sse]

        history.assert_awaited_once_with(db, 12, "session", window_size=10)
        decision.assert_awaited_once()
        self.assertIn(request_query, decision.call_args.args[0][-1]["content"])
        self.assertEqual([call.args for call in rag.await_args_list], [
            (db, "云帆启动命令"), (db, "表格DOCX的容器启动命令"),
        ])
        self.assertTrue(all(call.kwargs == {"user_id": 12} for call in rag.await_args_list))
        weather.assert_awaited_once_with("苏州")
        file_list.assert_awaited_once_with(db, user_id=12)
        self.assertEqual(len(requests), 1)
        self.assertEqual(json.loads(requests[0].content)["query"], "Python 3.14　发布流程")
        messages = generate.call_args.args[0]
        self.assertIn("搜不到或未调用工具", messages[0]["content"])
        results = {item["tool_call_id"]: item["content"] for item in messages if item["role"] == "tool"}
        self.assertEqual(list(results), [call.id for call in calls])
        self.assertIn("内部检索片段", results["rag"])
        self.assertEqual(json.loads(results["web"])["status"], "success")
        self.assertEqual(results["weather"], "天气结果")
        self.assertEqual(json.loads(results["overview"])["status"], "empty")
        for call_id in ("overview-bad-id", "overview-bad-field", "overview-bad-json",
                        "overview-bad-shape", "overview-array"):
            self.assertEqual(json.loads(results[call_id])["code"], "invalid_arguments")
        for call_id in ("bad-json", "bad-shape", "bad-arg", "bad-extra", "bad-weather", "unknown",
                        "duplicate", "forged-owner"):
            self.assertEqual(json.loads(results[call_id])["status"], "error")
        self.assertEqual(json.loads(results["private"])["code"], "query_restricted")
        self.assertEqual(json.loads(results["punctuation"])["code"], "query_restricted")
        self.assertEqual(json.loads(results["reordered"])["code"], "query_restricted")
        self.assertEqual(json.loads(results["rag-missing"])["code"], "invalid_arguments")
        self.assertEqual(json.loads(results["duplicate"])["code"], "search_limit")
        self.assertEqual(events, ['data: {"content": "离线回答"}\n\n', "data: [DONE]\n\n"])
        self.assertEqual([call.args for call in save.await_args_list], [
            (db, 12, "session", "user", request_query),
            (fresh_db, 12, "session", "assistant", "离线回答"),
        ])

    async def test_single_rag_keeps_rewritten_followup(self):
        call = tool_call("followup", "search_knowledge_base", '{"query":"那它呢"}')
        rewritten = "云帆平台的发布窗口是什么？"
        with (
            patch.object(agent_service.memory_service, "get_chat_history", new=AsyncMock(return_value=[])),
            patch.object(agent_service.memory_service, "save_message", new=AsyncMock()),
            patch.object(agent_service, "rewrite_user_query_json_mode", new=AsyncMock(return_value=rewritten)),
            patch.object(agent_service, "get_llm_decision", new=AsyncMock(return_value=SimpleNamespace(tool_calls=[call]))),
            patch.object(agent_service, "search_knowledge_base", new=AsyncMock(return_value="内部资料")) as search,
            patch.object(agent_service, "get_llm_stream_response", new=AsyncMock(return_value=SimpleNamespace(close=AsyncMock()))),
        ):
            db = object()
            stream = await agent_service.process_chat_request(db, 12, "session", "那它呢", BackgroundTasks())
            await stream.aclose()
        search.assert_awaited_once_with(db, rewritten, user_id=12)

    async def test_internal_question_without_tool_passes_no_evidence_to_final_generation(self):
        question = "公司内部的发布审批流程是什么"
        with (
            patch.object(agent_service.memory_service, "get_chat_history", new=AsyncMock(return_value=[])),
            patch.object(agent_service.memory_service, "save_message", new=AsyncMock()),
            patch.object(agent_service, "rewrite_user_query_json_mode", new=AsyncMock(return_value=question)),
            patch.object(agent_service, "get_llm_decision",
                         new=AsyncMock(return_value=SimpleNamespace(tool_calls=None))),
            patch.object(agent_service, "get_llm_stream_response", new=AsyncMock()) as generate,
            patch.object(agent_service, "search_knowledge_base", new=AsyncMock()) as rag,
        ):
            await agent_service.process_chat_request(object(), 12, "session", question, BackgroundTasks())

        rag.assert_not_awaited()
        messages = generate.call_args.args[0]
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        self.assertIn("优先调用 search_knowledge_base", messages[0]["content"])
        self.assertIn("不得虚构内部知识库依据", messages[0]["content"])


class KnowledgeOverviewTest(unittest.IsolatedAsyncioTestCase):
    async def test_statistics_use_real_service_with_mock_user_rows(self):
        from tools.knowledge_overview_tool import get_knowledge_base_overview

        rows_by_user = {
            12: [{"source": "制度.pdf", "file_type": "pdf"}] * 8
                + [{"source": "说明.md", "file_type": "md"}] * 3,
            99: [{"source": "私人.md", "file_type": "md"}],
        }
        db = MagicMock(spec=AsyncSession)
        db.in_transaction.return_value = False

        async def execute(statement):
            sql = statement.compile(dialect=postgresql.dialect())
            self.assertIn("WHERE documents.user_id", str(sql))
            self.assertIn("SELECT documents.metadata_info", str(sql))
            self.assertNotIn("documents.content", str(sql))
            self.assertNotIn("documents.embedding", str(sql))
            rows = rows_by_user.get(sql.params["user_id_1"], [])
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))

        db.execute.side_effect = execute
        with patch.object(httpx.AsyncClient, "send", new=AsyncMock()) as send:
            first = json.loads(await get_knowledge_base_overview(db, 12))
            second = json.loads(await get_knowledge_base_overview(db, 99))
            empty = json.loads(await get_knowledge_base_overview(db, 100))
        send.assert_not_awaited()
        self.assertEqual(first, {
            "status": "success", "total_files": 2, "total_chunks": 11,
            "files": [
                {"file_name": "制度.pdf", "file_type": "pdf", "chunk_count": 8},
                {"file_name": "说明.md", "file_type": "md", "chunk_count": 3},
            ],
        })
        self.assertEqual(second, {
            "status": "success", "total_files": 1, "total_chunks": 1,
            "files": [{"file_name": "私人.md", "file_type": "md", "chunk_count": 1}],
        })
        self.assertEqual(empty, {"status": "empty", "total_files": 0, "total_chunks": 0, "files": []})
        self.assertEqual(db.execute.await_count, 3)
        self.assertEqual(db.rollback.await_count, 3)
        self.assertEqual(db.no_autoflush.__enter__.call_count, 3)
        db.add.assert_not_called()
        db.delete.assert_not_awaited()
        db.flush.assert_not_awaited()
        db.commit.assert_not_awaited()

    async def test_query_error_and_cancellation_preserve_transaction_boundary(self):
        from tools.knowledge_overview_tool import get_knowledge_base_overview

        for existing_transaction in (False, True):
            with self.subTest(existing_transaction=existing_transaction):
                db = MagicMock(spec=AsyncSession)
                db.in_transaction.return_value = existing_transaction
                db.execute.side_effect = RuntimeError("private SQL details")
                result = await get_knowledge_base_overview(db, 12)
                self.assertEqual(json.loads(result)["status"], "error")
                self.assertNotIn("total_files", json.loads(result))
                self.assertNotIn("private SQL details", result)
                self.assertEqual(db.rollback.await_count, int(not existing_transaction))

        db = MagicMock(spec=AsyncSession)
        db.in_transaction.return_value = False
        db.execute.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await get_knowledge_base_overview(db, 12)
        db.rollback.assert_awaited_once()


class IsolationAndStreamTest(unittest.IsolatedAsyncioTestCase):
    def test_rerank_title_comes_from_same_markdown_without_displacing_body(self):
        def item(source, index, content):
            return {"source": source, "chunk_index": index, "content": content}

        candidates = [
            item("guide.md", 1, "## 启动命令\n示例命令"),
            item("other.md", 2, "其他文档正文"),
            item("guide.md", 0, "# 操作手册\n简介"),
            item("guide.md", 2, "甲" * 350),
            item("table.docx", 0, "# 表格"),
            item("table.docx", 1, "表格正文"),
        ]
        self.assertEqual(rag_tool.build_rerank_documents(candidates), [
            "# 操作手册\n## 启动命令\n示例命令", "其他文档正文", "# 操作手册\n简介",
            "甲" * 350, "# 表格", "表格正文",
        ])

    async def test_rag_filters_before_top_k_and_releases_read_transaction(self):
        result = SimpleNamespace(all=lambda: [])
        db = SimpleNamespace(execute=AsyncMock(return_value=result), rollback=AsyncMock())
        with patch.object(rag_tool, "get_text_embedding", new=AsyncMock(return_value=[0.0] * 1024)):
            answer = await rag_tool.search_knowledge_base(db, "内部流程", user_id=12)
        self.assertEqual(db.execute.await_count, 2)
        for call in db.execute.await_args_list:
            statement = call.args[0].compile(dialect=postgresql.dialect())
            sql = str(statement)
            self.assertLess(sql.index("WHERE documents.user_id"), sql.index("ORDER BY"))
            self.assertLess(sql.index("ORDER BY"), sql.index("LIMIT"))
            self.assertEqual(statement.params["user_id_1"], 12)
        self.assertIn("@@", str(statement))
        db.rollback.assert_awaited_once()
        self.assertIn("未找到", answer)

    async def test_v21_rerank_query_and_threshold(self):
        rows = [(1, "高分", {}), (2, "边界", {}), (3, "低分", {})]
        query = "问" * 200 + "尾部"
        sent = {}

        def rerank(request):
            sent.update(json.loads(request.content))
            return httpx.Response(200, json={"results": [
                {"index": 0, "relevance_score": 0.9},
                {"index": 1, "relevance_score": 0.10},
                {"index": 2, "relevance_score": 0.09},
            ]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(rerank))
        with (
            patch.object(rag_tool, "recall_chunks", new=AsyncMock(return_value=rows)),
            patch.object(rag_tool.httpx, "AsyncClient", return_value=client),
            patch.object(rag_tool.settings, "rerank_top_k", 5),
            patch.object(rag_tool.settings, "rerank_score_threshold", 0.10),
        ):
            answer = await rag_tool.search_knowledge_base(None, query, user_id=12)
        self.assertEqual(sent["query"], "问" * 200)
        self.assertEqual(sent["top_n"], 5)
        self.assertIn("高分", answer)
        self.assertIn("边界", answer)
        self.assertNotIn("低分", answer)

    async def test_rag_uses_original_index_and_preserves_fallbacks(self):
        for score, expected in ((0.99, "第二段"), (0.0, "第二段"), (None, "第一段")):
            with self.subTest(score=score):
                result = SimpleNamespace(all=lambda: [
                    (1, "第一段", {"source": "first.txt"}), (2, "第二段", {"source": "second.txt"}),
                ])
                db = SimpleNamespace(execute=AsyncMock(return_value=result), rollback=AsyncMock())

                def rerank(request):
                    db.rollback.assert_awaited_once()
                    if score is None:
                        raise httpx.ReadTimeout("offline reranker timeout", request=request)
                    return httpx.Response(200, json={"results": [{"index": 1, "relevance_score": score}]})

                client = httpx.AsyncClient(transport=httpx.MockTransport(rerank))
                with (
                    patch.object(rag_tool.httpx, "AsyncClient", return_value=client),
                    patch.object(rag_tool, "get_text_embedding", new=AsyncMock(return_value=[0.0] * 1024)),
                    patch.object(rag_tool.settings, "rerank_score_threshold", 0.25),
                ):
                    answer = await rag_tool.search_knowledge_base(db, "内部流程", user_id=12)
                self.assertIn(expected, answer)
                self.assertIn("【来源文件：second.txt】\n第二段", answer)
                if score is not None:
                    self.assertNotIn("第一段", answer)

    async def test_upload_list_and_delete_take_authenticated_user(self):
        owner = SimpleNamespace(id=12)
        db = SimpleNamespace(rollback=AsyncMock())
        upload = SimpleNamespace(filename="report.txt", read=AsyncMock(return_value=b"test"), close=AsyncMock())
        service = knowledge.knowledge_service
        with (
            patch.object(service, "save_knowledge_file", new=AsyncMock()) as save,
            patch.object(service, "get_knowledge_file_list", new=AsyncMock(return_value=[])) as list_files,
            patch.object(service, "delete_knowledge_file", new=AsyncMock(return_value=1)) as delete,
        ):
            await knowledge.upload_knowledge_file(upload, owner, db)
            await knowledge.get_knowledge_documents(owner, db)
            await knowledge.delete_knowledge_document("report.txt", owner, db)
        save.assert_awaited_once_with(db=db, file_name="report.txt", file_content=b"test", user_id=12)
        list_files.assert_awaited_once_with(db, user_id=12)
        delete.assert_awaited_once_with(db=db, file_name="report.txt", user_id=12)
        db.rollback.assert_awaited_once()
        upload.close.assert_awaited_once()

    async def test_document_owner_has_foreign_key_and_index(self):
        owner = Document.__table__.c.user_id
        self.assertFalse(owner.nullable)
        self.assertTrue(owner.index)
        self.assertEqual({key.target_fullname for key in owner.foreign_keys}, {"users.id"})

    async def test_stream_persists_before_done_and_rejects_incomplete_answers(self):
        for reason, save_error in (("stop", False), (None, False), ("length", False), ("stop", True)):
            with self.subTest(reason=reason, save_error=save_error):
                async def upstream():
                    yield SimpleNamespace(choices=[
                        SimpleNamespace(delta=SimpleNamespace(content="片段"), finish_reason=reason)
                    ])

                async def save_message(db, user_id, session_id, role, content):
                    if role == "assistant" and save_error:
                        raise RuntimeError("offline commit failure")

                stream = upstream()
                with (
                    patch.object(agent_service.memory_service, "get_chat_history", new=AsyncMock(return_value=[])),
                    patch.object(agent_service.memory_service, "save_message",
                                 new=AsyncMock(side_effect=save_message)) as save,
                    patch.object(agent_service, "AsyncSessionLocal"),
                    patch.object(agent_service, "rewrite_user_query_json_mode", new=AsyncMock(return_value="你好")),
                    patch.object(agent_service, "get_llm_decision",
                                 new=AsyncMock(return_value=SimpleNamespace(tool_calls=[]))),
                    patch.object(agent_service, "get_llm_stream_response", new=AsyncMock(return_value=stream)),
                ):
                    output = await agent_service.process_chat_request(object(), 12, "session", "你好", BackgroundTasks())
                    events = []
                    async for event in output:
                        if event == "data: [DONE]\n\n":
                            self.assertEqual(save.await_args.args[3:], ("assistant", "片段"))
                        events.append(event)
                if reason == "stop" and not save_error:
                    self.assertEqual(events[-1], "data: [DONE]\n\n")
                else:
                    self.assertIn("error", json.loads(events[-1].removeprefix("data: ")))
                    self.assertEqual(save.await_count, 2 if save_error else 1)

    async def test_disconnect_closes_unstarted_upstream_before_background(self):
        from starlette.requests import ClientDisconnect

        events = []
        stream = SimpleNamespace(close=AsyncMock(side_effect=lambda: events.append("close")))
        tasks = BackgroundTasks()
        async def background():
            events.append("background")
        tasks.add_task(background)
        with (
            patch.object(agent_service.memory_service, "get_chat_history", new=AsyncMock(return_value=[])),
            patch.object(agent_service.memory_service, "save_message", new=AsyncMock()) as save,
            patch.object(agent_service, "rewrite_user_query_json_mode", new=AsyncMock(return_value="你好")),
            patch.object(agent_service, "get_llm_decision", new=AsyncMock(return_value=SimpleNamespace(tool_calls=[]))),
            patch.object(agent_service, "get_llm_stream_response", new=AsyncMock(return_value=stream)),
        ):
            response = await chat.chat_endpoint(
                SimpleNamespace(query="你好", session_id="session"), tasks, SimpleNamespace(id=12), object()
            )
            async def disconnect(message):
                raise OSError("offline disconnect")
            with self.assertRaises(ClientDisconnect):
                await response({"type": "http", "asgi": {"spec_version": "2.4"}}, asyncio.Event().wait, disconnect)

        self.assertEqual(events, ["close", "background"])
        self.assertEqual(save.await_count, 1)

    async def test_partial_stream_cancellation_does_not_save_assistant(self):
        class Upstream:
            async def __aiter__(self):
                yield SimpleNamespace(choices=[
                    SimpleNamespace(delta=SimpleNamespace(content="未完成"), finish_reason=None)
                ])
                await asyncio.Event().wait()

            close = AsyncMock()

        upstream = Upstream()
        with (
            patch.object(agent_service.memory_service, "get_chat_history", new=AsyncMock(return_value=[])),
            patch.object(agent_service.memory_service, "save_message", new=AsyncMock()) as save,
            patch.object(agent_service, "rewrite_user_query_json_mode", new=AsyncMock(return_value="你好")),
            patch.object(agent_service, "get_llm_decision", new=AsyncMock(return_value=SimpleNamespace(tool_calls=[]))),
            patch.object(agent_service, "get_llm_stream_response", new=AsyncMock(return_value=upstream)),
        ):
            response = await chat.chat_endpoint(
                SimpleNamespace(query="你好", session_id="session"),
                BackgroundTasks(), SimpleNamespace(id=12), object(),
            )
            first_chunk = asyncio.Event()

            async def send(message):
                if message.get("more_body"):
                    first_chunk.set()

            async def receive():
                await first_chunk.wait()
                return {"type": "http.disconnect"}

            await asyncio.wait_for(
                response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send), 2
            )

        upstream.close.assert_awaited_once()
        save.assert_awaited_once_with(ANY, 12, "session", "user", "你好")

    async def test_close_error_does_not_mask_generator_cancellation(self):
        generator = SimpleNamespace(aclose=AsyncMock(side_effect=asyncio.CancelledError()))
        upstream = SimpleNamespace(close=AsyncMock(side_effect=OSError("close failed")))
        stream = agent_service.ChatResponseStream(generator, upstream)
        with self.assertRaises(asyncio.CancelledError):
            await stream.aclose()
        await stream.aclose()
        upstream.close.assert_awaited_once()

    async def test_close_at_done_preserves_success_status(self):
        async def chunks():
            yield SimpleNamespace(choices=[
                SimpleNamespace(delta=SimpleNamespace(content="完整回答"), finish_reason="stop")
            ])

        upstream = MagicMock()
        upstream.__aiter__.side_effect = chunks
        upstream.close = AsyncMock()
        tasks = BackgroundTasks()
        with (
            patch.object(agent_service.memory_service, "get_chat_history", new=AsyncMock(return_value=[])),
            patch.object(agent_service.memory_service, "save_message", new=AsyncMock()),
            patch.object(agent_service, "AsyncSessionLocal"),
            patch.object(agent_service, "rewrite_user_query_json_mode", new=AsyncMock(return_value="你好")),
            patch.object(agent_service, "get_llm_decision", new=AsyncMock(return_value=SimpleNamespace(tool_calls=[]))),
            patch.object(agent_service, "get_llm_stream_response", new=AsyncMock(return_value=upstream)),
        ):
            output = await agent_service.process_chat_request(object(), 12, "session", "你好", tasks)
            async for event in output:
                if event == "data: [DONE]\n\n":
                    break
            await output.aclose()
        self.assertEqual(tasks.tasks[0].kwargs["status_code"], 200)
        self.assertIsNone(tasks.tasks[0].kwargs["error_message"])

    async def test_read_history_uses_user_and_session_and_releases_connection(self):
        memory = agent_service.memory_service
        records = SimpleNamespace(all=lambda: [("assistant", "最近"), ("user", "先前")])
        db = SimpleNamespace(execute=AsyncMock(return_value=records), rollback=AsyncMock())
        history = await memory.get_chat_history(db, 12, "session")
        self.assertEqual(history, [{"role": "user", "content": "先前"}, {"role": "assistant", "content": "最近"}])
        statement = db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
        self.assertEqual(statement.params["user_id_1"], 12)
        self.assertEqual(statement.params["session_id_1"], "session")
        db.rollback.assert_awaited_once()
        db.execute.side_effect = RuntimeError("offline read failure")
        self.assertEqual(await memory.get_chat_history(db, 12, "session"), [])
        self.assertEqual(db.rollback.await_count, 2)


class PublicWebToolTest(unittest.IsolatedAsyncioTestCase):
    async def call_with_transport(self, handler, query="Python 3.14"):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with (
            patch.object(public_web_tool.httpx, "AsyncClient", return_value=client),
            patch.object(public_web_tool.settings, "tavily_api_key", "fake-offline-key"),
        ):
            return json.loads(await public_web_tool.search_public_web(query))

    async def test_success_uses_fixed_payload_and_returns_only_five_valid_results(self):
        seen_requests = []

        def handler(request):
            seen_requests.append(request)
            entries = [
                None,
                {"title": "Missing URL", "content": "Summary"},
                {"title": "Invalid URL", "url": "file:///etc/passwd", "content": "Summary"},
                {"title": "Invalid host", "url": "https:///path", "content": "Summary"},
                {"title": "Invalid port", "url": "https://example.org:abc", "content": "Summary"},
                {"title": "Port zero", "url": "https://example.org:0", "content": "Summary"},
                {"title": "Userinfo", "url": "https://fake@other.example", "content": "Summary"},
                {"title": "Embedded space", "url": "https://example.org/a b", "content": "Summary"},
                {"title": "Backslash", "url": "https://example.org/a\\b", "content": "Summary"},
            ]
            for index in range(7):
                entries.append({
                    "title": "Title " + "t" * 250,
                    "url": f"https://example.org/{index}",
                    "content": "Summary " + "s" * 1200,
                    "score": [0.8, "invalid", True, -0.1, 1.1, None, None][index],
                    "published_date": "2026-01-01",
                })
            return httpx.Response(200, json={"results": entries})

        result = await self.call_with_transport(handler, "  Python 3.14  ")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["query"], "Python 3.14")
        self.assertEqual(len(seen_requests), 1)
        request = seen_requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://api.tavily.com/search")
        self.assertEqual(request.headers["Authorization"], "Bearer fake-offline-key")
        self.assertEqual(json.loads(request.content), {
            "query": "Python 3.14", "search_depth": "basic", "max_results": 5,
            "include_answer": False, "include_raw_content": False, "include_images": False,
            "auto_parameters": False,
        })
        results = result["results"]
        self.assertEqual([item["url"] for item in results], [
            f"https://example.org/{index}" for index in range(5)
        ])
        self.assertEqual(results[0], {
            "title": "Title " + "t" * 194, "url": "https://example.org/0",
            "content": "Summary " + "s" * 992, "score": 0.8,
        })
        for item in results[1:]:
            self.assertEqual(set(item), {"title", "url", "content"})

    async def test_invalid_queries_and_missing_key_do_not_create_client(self):
        with patch.object(public_web_tool.httpx, "AsyncClient") as client:
            for query in (None, 17, "", "   ", "x" * 401):
                with self.subTest(query_type=type(query)):
                    result = json.loads(await public_web_tool.search_public_web(query))
                    self.assertEqual(result["status"], "error")
                    if query == "x" * 401:
                        self.assertIn("400", result["message"])
            with patch.object(public_web_tool.settings, "tavily_api_key", " "):
                result = json.loads(await public_web_tool.search_public_web("Python"))
                self.assertEqual(result["status"], "error")
                self.assertIn("TAVILY_API_KEY", result["message"])
            client.assert_not_called()

    async def test_http_errors_do_not_retry_or_log_key(self):
        for status, expected_message in (
            (301, "Tavily 返回非成功状态。"),
            (400, "Tavily 返回非成功状态。"),
            (401, "Tavily 认证或权限校验失败。"),
            (403, "Tavily 认证或权限校验失败。"),
            (429, "Tavily 请求频率受限。"),
            (432, "Tavily 返回非成功状态。"),
            (433, "Tavily 返回非成功状态。"),
            (500, "Tavily 服务暂时不可用。"),
            (503, "Tavily 服务暂时不可用。"),
        ):
            with self.subTest(status=status):
                requests = []
                logs = []

                def handler(request):
                    requests.append(request)
                    return httpx.Response(status, content=b"fake-offline-key")

                sink_id = public_web_tool.logger.add(logs.append)
                try:
                    result = await self.call_with_transport(handler)
                finally:
                    public_web_tool.logger.remove(sink_id)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["http_status"], status)
                self.assertEqual(result["message"], expected_message)
                self.assertEqual(result["results"], [])
                self.assertEqual(len(requests), 1)
                self.assertIn(str(status), "".join(logs))
                self.assertNotIn("fake-offline-key", "".join(logs))
                self.assertNotIn("fake-offline-key", json.dumps(result))

    async def test_network_error_and_timeout(self):
        for error_type, message in (
            (httpx.ConnectError, "网络请求失败"),
            (httpx.ReadTimeout, "超时"),
        ):
            with self.subTest(error_type=error_type):
                def handler(request):
                    raise error_type("fake-offline-key", request=request)

                result = await self.call_with_transport(handler)
                self.assertEqual(result["status"], "error")
                self.assertIn(message, result["message"])
                self.assertNotIn("fake-offline-key", json.dumps(result))

    async def test_empty_results_and_malformed_responses_are_distinct(self):
        empty = await self.call_with_transport(
            lambda request: httpx.Response(200, json={"results": []}),
            query="x" * 400,
        )
        self.assertEqual(empty, {"status": "empty", "query": "x" * 400, "results": []})
        for body in (b"invalid JSON", b"[]", b"{}", b'{"results":{}}', b'{"results":[null,{}]}'):
            with self.subTest(body=body):
                result = await self.call_with_transport(lambda request: httpx.Response(200, content=body))
                self.assertEqual(result["status"], "error")
                self.assertIn("响应格式错误", result["message"])

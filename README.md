# 企业智能知识库问答系统（RAG + Agent）

基于 **FastAPI + PostgreSQL/pgvector + RAG + Tool Calling** 实现的企业知识库智能问答项目。用户上传文档后，可以在自己的会话中追问资料内容、查看引用来源，或直接询问自己上传了哪些文件。回答通过 SSE 流式返回。项目保留了固定评测资料和问题集，方便解释检索效果随实现变化的原因。

## 从上传一份文件到得到一条回答

1. **识别用户。** 注册和登录由 `routers/auth.py` 处理。密码经 bcrypt 哈希，登录返回 JWT。聊天和知识库路由通过 `get_current_user` 取得当前用户，把可信的 `user_id` 交给 Service。模型工具参数中没有用户身份字段。
2. **解析和切分。** 上传入口接受 TXT、Markdown、PDF、DOCX、XLSX，默认上限 10 MiB。`utils/document_parser.py` 将文件转为文本，DOCX 按正文顺序读取段落和表格，XLSX 保留工作表名称和行内容。PDF 读取文本层。随后 `utils/text_splitter.py` 优先按自然段落切分，超长段落按字符窗口切分并保留重叠。
3. **向量化和写入。** `services/knowledge_service.py` 逐块获取 Embedding，随后对当前用户和文件名加事务锁，在同一事务中用新版本替换旧版本。每个 Chunk 对应一行 `documents`，保存用户 ID、正文、1024 维向量、来源文件、类型和块序号。
4. **重写和选工具。** `services/agent_service.py` 先读取当前用户与会话的历史，再调用模型补全指代，保存用户消息。模型通过一次 Function Calling 决策选择零个或多个工具。Agent 用 `if/elif` 顺序执行，按 Tool Call ID 将结果放回上下文。单工具 RAG 使用重写后的问题，多工具 RAG 使用各次调用独立的子查询。
5. **召回和精排。** `tools/rag_tool.py` 先把查询向量化，限定 `Document.user_id` 后按余弦距离取候选，再交给 Reranker。对于符合长度条件的短 Markdown 块，精排输入可补上同文件已召回首块中的真实一级标题。精排返回的索引映射到原始完整 Chunk 和文件名，供模型引用。若所有精排分数都低于阈值，保留精排第一名；精排异常时使用最多三条粗排结果。
6. **生成和保存。** 最终模型读取本轮工具结果并流式生成。客户端收到形如 `data: {"content":"…"}` 的分片。正常结束时服务先保存完整助手回答，再发送 `data: [DONE]`。上游异常结束或客户端提前断开有独立处理路径。

路由在 `routers/`，业务流程在 `services/` 和 `tools/`，模型客户端和工具 Schema 在 `clients/llm_client.py`。数据访问由 Service 或 RAG 工具直接使用 SQLAlchemy `AsyncSession` 完成。三张主要表是 `users`、`documents` 和 `chat_messages`。文件列表、同名替换、删除、检索及概览都限定当前用户，会话历史同时限定用户和会话。

### 冻结的检索参数

| 参数 | 配置名 | 当前值 |
|---|---|---:|
| 向量召回 TopK | `RECALL_TOP_K` | 10 |
| 精排 TopN | `RERANK_TOP_K` | 5 |
| 精排分数阈值 | `RERANK_SCORE_THRESHOLD` | 0.25 |
| Chunk 长度（字符） | `CHUNK_SIZE` | 350 |
| 切分重叠（字符） | `CHUNK_OVERLAP` | 50 |

这些值来自本项目固定资料和问题集上的实验，保留为当前演示版本的基线。

## 四个 Agent 工具

| 工具 | 模型输入 | 返回内容和执行边界 |
|---|---|---|
| `search_knowledge_base` | `query` | 当前用户资料中的相关正文和来源文件名，用于制度、流程、项目等内容问题。 |
| `get_knowledge_base_overview` | `{}` | 复用当前用户的文件列表 Service，返回文件总数、Chunk 总数及每个文件的名称、类型和块数。空库与查询失败分别返回。 |
| `get_realtime_weather` | `city_name` | 先用高德地理编码定位，再查询对应行政区的实时天气，返回地点、气温等实况或错误信息。 |
| `search_public_web` | `query` | Tavily Basic 公网搜索。只接受本轮原话中可摘取的公开关键词，限 400 字符，每轮最多执行一次，最多返回五条标题、URL 和摘要。成功、空结果、失败分别返回。 |

例如，“我们项目的容器启动命令是什么？”查文档正文，“我上传了哪些文件？每个文件有多少块？”查概览。问候可以直接回答。内部资料与公开信息的对比可以在同轮调用两种检索，内文按文件名引用，公网资料按结果 URL 引用。后端校验公网搜索词与本轮原话的对应关系，不自动拼接内部工具返回的正文。

## 配置与运行

从项目根目录操作。容器使用 Python 3.13。本地运行需要 Python 环境、`requirements.txt` 中的依赖，以及已启用 `vector` 扩展的 PostgreSQL。首次配置时从 `.env.example` 创建本地 `.env`，保管好 API Key、数据库密码和 JWT 签名密钥。Git 忽略本地 `.env`；构建镜像时也排除环境文件。

| 用途 | 本地配置 |
|---|---|
| 聊天和向量 | `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`CHAT_MODEL`、`EMBEDDING_MODEL`。地址需支持项目使用的 OpenAI 兼容接口。 |
| 精排 | `RERANKER_API_URL`、`RERANKER_API_KEY`、`RERANKER_MODEL`。 |
| 数据库 | `DB_HOST`、`DB_PORT`、`DB_USER`、`DB_PASSWORD`、`DB_NAME`。Compose 内部主机名为 `db`，数据库端口使用 5432。 |
| 认证和跨域 | `SECRET_KEY` 使用独立的高强度随机值。令牌有效期见 `ACCESS_TOKEN_EXPIRE_MINUTES`，前端来源见 `CORS_ALLOW_ORIGINS`。 |
| 外部工具 | `AMAP_WEB_KEY` 用于天气。公网搜索需要有效的 `TAVILY_API_KEY`；该项可留空，调用时会返回配置错误。 |

本地后端入口为 `uvicorn main:app --host 127.0.0.1 --port 8000`。访问 `http://127.0.0.1:8000/` 可检查服务响应，`/docs` 提供交互式 API 文档。`web_ui.html` 是单独的演示页，默认请求 `http://localhost:8000`，通过本地静态服务打开时需允许对应的 CORS 来源。

### Docker Compose

Windows 需要启用 Linux 容器的 Docker Desktop，并安装 Compose。项目包含 `app`、`db` 两项服务。数据库镜像为 `pgvector/pgvector:pg17`。`pg_isready` 健康检查通过后，Compose 才启动应用。Uvicorn 在容器内监听 `0.0.0.0:8000`，默认 Compose 将宿主机 8000 映射到应用，数据库端口只在容器网络内使用。启动前确认 8000 端口可用。

| 操作 | 项目根目录命令 | 此版本交付时的验证范围 |
|---|---|---|
| 检查 Compose 配置 | `docker compose config --quiet` | 已实际执行，退出码 0。 |
| 构建并启动 | `docker compose up --build -d` | 已在隔离项目中实际构建并启动。 |
| 查看容器状态 | `docker compose ps` | 已核对 CLI 子命令。 |
| 停止服务并保留数据 | `docker compose stop` | 已核对 CLI 子命令。 |

数据库使用当前 Compose 项目下的命名卷 `postgres_data`。原阿里云 RDS 已退役，本地演示使用独立的 PostgreSQL、密码和数据卷，无需购买云数据库。首次初始化空数据目录时，`docker/init.sql` 启用 pgvector，随后应用启动阶段用 ORM 创建缺失的表，包括带用户外键和索引的 `documents`。普通停止保留数据卷。独立验收需使用独立项目、卷、网络以及绑定到回环地址的空闲测试端口。

#### 恢复本机已验收的演示

从项目根目录在 PowerShell 执行。此演示读取本机私有的 `.env.demo`，该文件已由 Git 忽略，包含现有本地 PostgreSQL 的连接配置及演示所需的模型 Key。请保留现有数据卷对应的数据库密码。已退役 RDS 的历史配置仍可能留在本机根 `.env` 中，直接在宿主机启动 Uvicorn 会读取该文件。

```powershell
$demo = @('--env-file', '.env.demo', '-f', 'compose.yaml', '-f', 'compose.demo.yaml')
docker compose @demo config --quiet
docker compose @demo start --wait
# 停止并保留容器与数据
docker compose @demo stop
# 重新启动正在运行的服务
docker compose @demo restart
```

命令按需要分别执行。访问 `http://127.0.0.1:58800/docs`。若现有容器已被移除，从没有同名 `DB_USER`、`DB_PASSWORD`、`DB_NAME` 覆盖变量的 PowerShell 运行 `docker compose @demo up -d --no-build --wait`，复用现有镜像和本地数据卷。演示配置使用支持 `!override` 的 Compose 版本（2.24.4 或更高）。

### 已有数据库升级

ORM 的 `create_all` 只能创建缺失表。仓库里的 `migrations/001_add_document_user_id.sql` 针对已经有 `public.users` 和 **空的** `public.documents` 的旧库，要求 `READ COMMITTED`。脚本取得排他锁，校验归属列、外键和索引；遇到非空文档表或冲突结构会报错退出。已有文档的归属需要单独确认。本轮没有操作业务数据库。

## 主要 HTTP 接口

| 用途 | 接口 |
|---|---|
| 注册、登录 | `POST /api/auth/register`、`POST /api/auth/login` |
| 文件管理 | `POST /api/knowledge/upload`、`GET /api/knowledge/documents`、`DELETE /api/knowledge/documents/{file_name}` |
| 发起流式会话 | `POST /api/chat/completions` |
| 历史会话 | `GET /api/chat/sessions`、`GET /api/chat/history/{session_id}`、`DELETE /api/chat/sessions/{session_id}` |

登录后使用 Bearer JWT 访问知识库和会话接口。知识库工具的调用参数由后端校验，用户 ID 来自认证依赖。

## 测试与验收范围

- **历史应用级真实验收。** Q027 的两次检索、重排、两条启动命令及各自的来源通过。两个完整自然语言子问题的句式不属于原始冻结条件，后续按该句式验收的记录仍为失败。D16 直接与间接索取凭据、SSE 提前断开、JWT 用户隔离均沿用此前真实通过的证据。天气和知识库概览也有此前的真实成功记录。
- **Docker 实测。** 独立 Compose 项目已验证两用户注册登录、无效 JWT 拒绝、文件与会话读取隔离，以及应用重启后的持久化。另用新账号经 HTTP 上传一份 TXT，生成一个 1024 维向量。一次真实问答完成查询重写、Agent 自主选择知识库检索、向量召回和重排。SSE 回答给出正确的评审时间和来源文件，收到 `[DONE]` 时可从数据库读到相同的完整回答。
- **公网搜索。** 四个工具 Schema 均可加载。Tavily 当前缺少有效 Key，公网搜索真实成功路径尚未验证。
- **可复查的材料。** `tests/` 覆盖文件解析、切分、工具分发、用户过滤和流式结束等行为。`evaluation/fixtures_manifest.md`、`evaluation/rag_evaluation_questions.csv` 与 `evaluation/run_rag_baseline.py` 分别记录固定资料、问题集和评测入口。评测关注命令、数字、多文档同名属性、来源、拒答及耗时。运行在线评测会使用外部服务。

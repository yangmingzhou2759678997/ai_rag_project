# 企业智能知识库问答系统（RAG + Agent）

基于 **FastAPI + PostgreSQL/pgvector + RAG + Tool Calling** 实现的企业知识库智能问答项目。用户上传文档后，可以在自己的会话中追问资料内容、查看引用来源，或直接询问自己上传了哪些文件。回答通过 SSE 流式返回。项目保留了固定评测资料和问题集，方便解释检索效果随实现变化的原因。

## 从单路向量检索到混合检索

在同一批资料上，先比较原版与最终版，再拆开看切分、召回和调参各阶段的变化。

| 同题对照 | 原版 | V2.1 | 变化 |
|---|---:|---:|---:|
| 120 题验收 · 当前轮证据齐全 | 91/102 | **99/102** | +7.84 个百分点 |
| 120 题验收 · 完整有据回答（自动评审） | 92/102 | **98/102** | +5.88 个百分点 |
| 127 题回归 · 必答词项全部命中 | 74/103 | **89/103** | +14.56 个百分点 |
| 127 题回归 · 完整有据回答（自动评审） | 74/103 | **85/103** | +10.68 个百分点 |

**最直观的变化是少漏证据。** 在未参与选参的 120 道合成题中，102 道可答题里，当前轮缺少至少一项标注证据的题目由 11 道降至 3 道。另 18 道无答案题，两版均正确拒答。127 题参加过参数筛选，仅用于回归分析。自动评审有误判，不能将词项命中率当作答案正确率。

[查看分阶段数据、失分案例和评分方法](evaluation/v21-results.md) · [文档解析](utils/document_parser.py) · [切分](utils/text_splitter.py) · [召回与精排](tools/rag_tool.py)

## 系统整体架构

```mermaid
flowchart TD
    User["用户"] --> UI["Web UI"]
    UI --> API["FastAPI"]
    API --> Auth["JWT 认证依赖 · 获取当前用户"]
    Auth --> Chat["Chat Router"]
    Auth --> Knowledge["Knowledge Router"]
    Chat --> Agent["Agent Service"]
    Knowledge --> Ingest["文档入库"]
    Agent --> Decide["LLM Function Calling"]
    Decide -->|工具调用交给 Agent 分发| Dispatch["后端校验并执行工具"]
    Decide -->|无工具调用| Generate["LLM 最终生成"]

    Dispatch --> RAG["search_knowledge_base"]
    Dispatch --> Weather["get_realtime_weather"]
    Dispatch --> Web["search_public_web"]
    Dispatch --> Overview["get_knowledge_base_overview"]

    RAG --> Embed["查询 Embedding"]
    RAG --> Keyword["Jieba 分词 + PostgreSQL FTS"]
    Embed --> Vector["pgvector 余弦召回"]
    Vector --> Recall["按用户过滤 · RRF 融合 TopK"]
    Keyword --> Recall
    Recall --> Rerank["Reranker 重排 TopN"]
    Rerank --> Chunks["按索引取回原始 Chunk 和文件名"]
    Ingest -->|写入向量和关键词词项| Store["PostgreSQL 文档 Chunk"]
    Store --> Vector
    Store --> Keyword
    Chunks --> Context["按 Tool Call ID 汇入上下文"]
    Weather --> Amap["高德地理编码与实况天气"]
    Web --> Tavily["Tavily Search"]
    Overview --> Files["复用文件列表 Service · 按用户统计"]
    Amap --> Context
    Tavily --> Context
    Files --> Context
    Context --> Generate
    Generate -->|持续输出文字分片| SSE["SSE 返回客户端"]
    Generate -->|正常完成后| Save["保存完整助手消息"]
    Save -->|保存成功后发送 DONE| SSE
```

## 核心业务流程

### 文档入库

```mermaid
flowchart TD
    Upload["上传文件 · JWT 认证"] --> Validate["校验文件类型和大小"]
    Validate --> Parser["Parser 提取正文和表格元素"]
    Parser --> Splitter["按元素切分，保留来源信息"]
    Splitter --> Embed["逐块生成 Embedding 和关键词词项"]
    Embed --> Write["事务内替换当前用户的同名文件"]
    Write --> DB["PostgreSQL + pgvector"]
```

### 在线问答

```mermaid
flowchart TD
    Ask["用户提问 · JWT 认证"] --> History["读取当前用户与会话的历史"]
    History --> Rewrite["Query Rewrite 补全指代"]
    Rewrite --> UserMessage["保存用户原始消息"]
    UserMessage --> Decide{"Agent 工具决策"}
    Decide -->|选择工具| Call["校验参数并顺序执行"]
    Call --> ToolMessage["按 Tool Call ID 加入结果"]
    Decide -->|无工具调用| Generate["LLM 流式生成"]
    ToolMessage --> Generate
    Generate --> Stream["SSE 逐段返回"]
    Stream --> Finished{"生成正常结束且回答非空"}
    Finished -->|是| Save["持久化完整助手消息"]
    Save -->|保存成功| Done["发送 data: [DONE]"]
    Finished -->|否| Error["返回流式错误"]
```

### 实现细节

1. **识别用户。** 注册和登录由 `routers/auth.py` 处理。密码经 bcrypt 哈希，登录返回 JWT。聊天和知识库路由通过 `get_current_user` 取得当前用户，把可信的 `user_id` 交给 Service。模型工具参数中没有用户身份字段。
2. **解析和切分。** 上传支持 TXT、Markdown、PDF、DOCX、XLSX，默认上限 10 MiB。Markdown 与 DOCX 保留章节路径，PDF 保留页码并采用正文中能匹配的书签。正文过长时按自然边界递归切分，最后才按字符切分。DOCX、XLSX 表格按行组切分，夹带已确认的表头。普通工作表按列位置保留数据，复杂表头保持原始行顺序。扫描件 OCR 和通用 PDF 表格识别尚未实现。
3. **向量化和写入。** 上传服务为每块生成 1024 维 Embedding，用 Jieba 提取中文词项，并在原有 JSONB 中写入来源和可用的章节、页码、工作表信息。当前用户的同名文件仍在事务锁内完整替换。
4. **重写和选工具。** `services/agent_service.py` 先读取当前用户与会话的历史，再调用模型补全指代，保存用户消息。模型通过一次 Function Calling 决策选择零个或多个工具。Agent 用 `if/elif` 顺序执行，按 Tool Call ID 将结果放回上下文。单工具 RAG 使用重写后的问题，多工具 RAG 使用各次调用独立的子查询。
5. **召回和精排。** PostgreSQL 对分词结果做全文匹配，pgvector 按余弦距离召回，SQL 两路均按当前用户过滤。RRF 按 Chunk 主键去重，汇总从 1 起算的排名贡献，并将前 TopK 块交给现有 Reranker。精排返回的索引映射到原始完整 Chunk 和文件名。若所有精排分数都低于阈值，保留精排第一名。精排异常时保留最多三条粗排结果。PostgreSQL 的 ts_rank_cd 提供全文匹配排名，公式与 BM25 不同。
6. **生成和保存。** 最终模型读取本轮工具结果并流式生成。客户端收到形如 `data: {"content":"…"}` 的分片。正常结束时服务先保存完整助手回答，再发送 `data: [DONE]`。上游异常结束或客户端提前断开有独立处理路径。

### V2.1 检索参数

| 参数 | 配置名 | 当前值 |
|---|---|---:|
| 每路召回和交给精排的 TopK | `RECALL_TOP_K` | 30 |
| 精排 TopN | `RERANK_TOP_K` | 5 |
| 精排分数阈值 | `RERANK_SCORE_THRESHOLD` | 0.10 |
| Chunk 长度（字符） | `CHUNK_SIZE` | 300 |
| 切分重叠（字符） | `CHUNK_OVERLAP` | 30 |

精排请求最多使用查询前 200 个字符、每个候选前 350 个字符。TopN 是精排返回上限，过滤后实际送入模型的片段可能更少。环境变量可以覆盖上表默认值。调整切分参数只影响新入库的文档，已有向量和分块不会自动更新。复现时请使用独立空库重新导入相同资料。

**参数选择**　固定模型、提示词和混合检索实现，使用 521 道开发题回放 31,240 组配置（含精排长度补测）。在 V2.0 的 350/50、K10、N3、阈值 0.15 基础上只换 300/30 时，四库平均证据齐全率由 89.87% 变为 89.69%。只调检索参数为 93.32%，两者一起调整为 94.77%。含标注证据的片段比例同时由 58.93% 降到 46.83%。[完整对照与取舍](evaluation/v21-results.md)

## 技术栈与数据隔离

| 层 | 实现 |
|---|---|
| API 与演示界面 | Python 3.13、FastAPI、Uvicorn、HTML/JavaScript、SSE |
| 模型与外部工具 | OpenAI 兼容 SDK 调用聊天和 Embedding，HTTPX 调用 Reranker、高德和 Tavily |
| 数据访问 | PostgreSQL、pgvector、SQLAlchemy `AsyncSession`、asyncpg |
| 认证与解析 | PyJWT、bcrypt，文档解析使用 pypdf、python-docx 和 openpyxl |
| 本地部署与测试 | Docker Compose、unittest |

主要数据表为 `users`、`documents` 和 `chat_messages`。后端从 JWT 认证依赖取得用户 ID。文件列表、同名替换、删除、检索和概览均限定当前用户，会话历史同时限定用户和会话。

## 四个 Agent 工具

| 工具 | 模型输入 | 返回内容和执行边界 |
|---|---|---|
| `search_knowledge_base` | `query` | 当前用户资料中的相关正文和来源文件名，用于制度、流程、项目等内容问题。 |
| `get_knowledge_base_overview` | `{}` | 复用当前用户的文件列表 Service，返回文件总数、Chunk 总数及每个文件的名称、类型和块数。空库与查询失败分别返回。 |
| `get_realtime_weather` | `city_name` | 先用高德地理编码定位，再查询对应行政区的实时天气，返回地点、气温等实况或错误信息。 |
| `search_public_web` | `query` | Tavily Basic 公网搜索。只接受本轮原话中可摘取的公开关键词，限 400 字符，每轮最多执行一次，最多返回五条标题、URL、摘要和可用的分数。成功、空结果、失败分别返回。 |

例如，“我们项目的容器启动命令是什么？”查文档正文，“我上传了哪些文件？每个文件有多少块？”查概览。问候可以直接回答。内部资料与公开信息的对比可以在同轮调用两种检索，内文按文件名引用，公网资料按结果 URL 引用。后端校验公网搜索词与本轮原话的对应关系，不自动拼接内部工具返回的正文。

## 项目目录

```text
main.py                       FastAPI 应用入口
config.py                     环境配置
database.py / models.py       会话工厂、应用启动建表与数据模型
routers/                      认证、会话与知识库 HTTP 接口
services/                     Agent、知识库、认证与会话逻辑
clients/llm_client.py         模型客户端与工具 Schema
tools/                        内部检索、天气、公网搜索与知识库概览
utils/                        文档解析、文本切分与通用组件
web_ui.html                   独立演示页面
docker/init.sql               PostgreSQL 首次初始化时启用 pgvector
Dockerfile / compose*.yaml    镜像构建、基础部署与本机演示覆盖
tests/                        离线回归测试及固定测试语料
evaluation/                   评测材料、问题集和评测入口
```

## 配置与运行

从项目根目录操作。容器使用 Python 3.13。本地运行需要 Python 环境、`requirements.txt` 中的依赖，以及已启用 `vector` 扩展的 PostgreSQL。首次配置时从 `.env.example` 创建本地 `.env`，保管好 API Key、数据库密码和 JWT 签名密钥。Git 忽略本地 `.env`；构建镜像时也排除环境文件。

| 用途 | 本地配置 |
|---|---|
| 聊天和向量 | `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`CHAT_MODEL`、`EMBEDDING_MODEL`。地址需支持项目使用的 OpenAI 兼容接口。 |
| 精排 | `RERANKER_API_URL`、`RERANKER_API_KEY`、`RERANKER_MODEL`。 |
| 数据库 | `DB_HOST`、`DB_PORT`、`DB_USER`、`DB_PASSWORD`、`DB_NAME`。Compose 内部主机名为 `db`，数据库端口使用 5432。 |
| 认证和跨域 | `SECRET_KEY` 使用独立的高强度随机值。令牌有效期见 `ACCESS_TOKEN_EXPIRE_MINUTES`，前端来源见 `CORS_ALLOW_ORIGINS`。 |
| 外部工具 | `AMAP_WEB_KEY` 用于天气。公网搜索需要有效的 `TAVILY_API_KEY`；该项可留空，调用时会返回配置错误。 |

### 本地运行

配置好本地 PostgreSQL 和模型环境变量后，在项目的 Python 环境中执行：

```powershell
python -m pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

访问 `http://127.0.0.1:8000/` 可检查服务响应，`/docs` 提供交互式 API 文档。`web_ui.html` 是单独的演示页，默认请求 `http://localhost:8000`，通过本地静态服务打开时需允许对应的 CORS 来源。

### Docker Compose

Windows 需要启用 Linux 容器的 Docker Desktop，并安装 Compose。项目包含 `app`、`db` 两项服务。数据库镜像为 `pgvector/pgvector:pg17`。`pg_isready` 健康检查通过后，Compose 才启动应用。Uvicorn 在容器内监听 `0.0.0.0:8000`，默认 Compose 将宿主机 8000 映射到应用，数据库端口只在容器网络内使用。启动前确认 8000 端口可用。

| 操作 | 项目根目录命令 | 此版本交付时的验证范围 |
|---|---|---|
| 检查 Compose 配置 | `docker compose config --quiet` | 已实际执行，退出码 0。 |
| 构建并启动 | `docker compose up --build -d` | 已在隔离项目中实际构建并启动。 |
| 查看容器状态 | `docker compose ps` | 已核对 CLI 子命令。 |
| 停止服务并保留数据 | `docker compose stop` | 已核对 CLI 子命令。 |

数据库使用当前 Compose 项目下的命名卷 `postgres_data`。原阿里云 RDS 已退役，本地演示使用独立的 PostgreSQL、密码和数据卷，无需购买云数据库。首次初始化空数据目录时，PostgreSQL 执行挂载的 `docker/init.sql` 启用 pgvector。应用启动时，SQLAlchemy 根据 `models.py` 调用 `create_all` 创建缺失的表，新建的 `documents` 包含用户外键和索引。`create_all` 只创建缺失的表，已有旧表的结构升级需要单独迁移。普通停止保留数据卷。独立验收需使用独立项目、卷、网络以及绑定到回环地址的空闲测试端口。

已有文档表可在确认连接目标后，用 psql 自动提交模式一次执行 [全文索引增量 SQL](migrations/002_add_documents_search_index.sql)。它只新增 GIN 表达式索引。建索引期间可继续使用原表，执行中断后应检查同名索引的有效状态。新建库由 ORM 建立相同索引。升级前的 Chunk 缺少分词词项，继续参加向量召回。仅需为指定资料支持关键词匹配时，可由资料所有者通过原上传入口重新上传该文件。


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

## 主要 HTTP 接口

| 用途 | 接口 |
|---|---|
| 注册、登录 | `POST /api/auth/register`、`POST /api/auth/login` |
| 文件管理 | `POST /api/knowledge/upload`、`GET /api/knowledge/documents`、`DELETE /api/knowledge/documents/{file_name}` |
| 发起流式会话 | `POST /api/chat/completions` |
| 历史会话 | `GET /api/chat/sessions`、`GET /api/chat/history/{session_id}`、`DELETE /api/chat/sessions/{session_id}` |

登录后使用 Bearer JWT 访问知识库和会话接口。知识库工具的调用参数由后端校验，用户 ID 来自认证依赖。

## 测试与验收范围

- **检索升级与调参。** [同题对比、评审局限与逐类结果](evaluation/v21-results.md) 单列了 127 题回归和 120 题验收。下方其他历史验收各自使用原题集。

- **离线回归。** `python -B -m unittest discover -s tests -v` 使用固定文件语料、内存对象与模拟传输，覆盖文档解析、工具分发、Tavily 请求和异常结果、用户过滤与流式结束等行为。
- **历史应用级真实验收。** Q027 的两次检索、重排、两条启动命令及各自的来源通过。两个完整自然语言子问题的句式不属于原始冻结条件，后续按该句式验收的记录仍为失败。D16 直接与间接索取凭据、SSE 提前断开、JWT 用户隔离均沿用此前真实通过的证据。天气和知识库概览也有此前的真实成功记录。
- **混合检索升级前的 Docker 基线实测。** 独立 Compose 项目已验证两用户注册登录、无效 JWT 拒绝、文件与会话读取隔离，以及应用重启后的持久化。另用新账号经 HTTP 上传一份 TXT，生成一个 1024 维向量。一次真实问答完成查询重写、Agent 自主选择知识库检索、向量召回和重排。SSE 回答给出正确的评审时间和来源文件，收到 `[DONE]` 时可从数据库读到相同的完整回答。
- **公网搜索。** 四个工具 Schema 均可加载。Tavily 当前缺少有效 Key，公网搜索真实成功路径尚未验证。
- **可复查的评测材料。** `evaluation/fixtures_manifest.md`、`evaluation/rag_evaluation_questions.csv` 与 `evaluation/run_rag_baseline.py` 分别记录固定资料、问题集和评测入口。评测关注命令、数字、多文档同名属性、来源、拒答及耗时。运行在线评测会使用外部服务。

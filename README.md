# 企业知识库问答系统（RAG + Agent）

使用 FastAPI、PostgreSQL 和 pgvector 实现多用户知识库。用户可上传 TXT、Markdown、PDF、DOCX 和 XLSX，在会话中追问、查看引用来源或查询已上传的文件。后端按用户隔离数据，通过 SSE 流式返回回答。

## 120 题独立验收

**在 102 道可答题中，送给模型的材料缺少至少一项标注证据的题目从 11 道降至 3 道，完整有据的回答从 92 道增至 98 道。** 另 18 道资料不足的问题，两版均正确拒答。

| 指标 | 原版 | V2.1 | 变化 |
|---|---:|---:|---:|
| 精排前来源文件 Recall@3 | 88.73% | **98.04%** | +9.31 个百分点 |
| 送入模型的来源文件 Recall@3 | 90.69% | **98.04%** | +7.35 个百分点 |
| 当前轮证据齐全率 | 89.22%（91/102） | **97.06%（99/102）** | +7.84 个百分点 |
| 完整有据回答率（模型评审） | 90.20%（92/102） | **96.08%（98/102）** | +5.88 个百分点 |
| 正确拒答率（模型评审） | 18/18 | **18/18** | 持平 |

验收使用 36 份虚构文档、12 个主题，题目未参与选参。原版按段落拼接、超长段滑窗，采用单路向量召回和精排。V2.1 按章节、正文和表格分别切分，融合向量与全文检索，再精排和过滤。表中差值反映整套改动的结果。

排名按来源文件去重。证据齐全要求当前轮材料覆盖指定来源的全部标注词。完整有据要求模型评审判定答全所问且未检出无依据或矛盾陈述。DeepSeek-V3 负责生成和匿名评审，存在误判风险。以上为合成题集上的结果。完整验收使用 v2.1.0，v2.1.1 保留同一套参数，主要调整代码可读性。

[120 题统计 CSV](evaluation/v21-120.csv) · [评测方法、分阶段对照和局限](evaluation/v21-results.md) · [文档解析](utils/document_parser.py) · [切分](utils/text_splitter.py) · [召回与精排](tools/rag_tool.py)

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
3. **向量化和写入。** 上传服务为每块生成 1024 维 Embedding，对中文用 Jieba 搜索模式分词，对英文、数字和带连字符或点号的编号用正则提取并转为小写，并在原有 JSONB 中写入来源和可用的章节、页码、工作表信息。当前用户的同名文件仍在事务锁内完整替换。
4. **重写和选工具。** `services/agent_service.py` 先读取当前用户与会话的历史，再调用模型补全指代，保存用户消息。模型通过一次 Function Calling 决策选择零个或多个工具。Agent 用 `if/elif` 顺序执行，按 Tool Call ID 将结果放回上下文。单工具 RAG 使用重写后的问题，多工具 RAG 使用各次调用独立的子查询。
5. **召回和精排。** 查询按原顺序取前 32 个不同词项，PostgreSQL 对分词结果做全文匹配，pgvector 按余弦距离召回，SQL 两路均按当前用户过滤。RRF 按 Chunk 主键去重，汇总从 1 起算的排名贡献，并将前 TopK 块交给现有 Reranker。精排返回的索引映射到原始完整 Chunk 和文件名。若所有精排分数都低于阈值，保留精排第一名。精排异常时保留最多三条粗排结果。PostgreSQL 的 ts_rank_cd 提供全文匹配排名，公式与 BM25 不同。
6. **生成和保存。** 最终模型读取本轮工具结果并流式生成。客户端收到形如 `data: {"content":"…"}` 的分片。正常结束时服务先保存完整助手回答，再发送 `data: [DONE]`。上游异常结束或客户端提前断开有独立处理路径。

### V2.1 检索参数

| 参数 | 配置名 | 当前值 |
|---|---|---:|
| 每路召回和交给精排的 TopK | `RECALL_TOP_K` | 30 |
| 精排 TopN | `RERANK_TOP_K` | 5 |
| 精排分数阈值 | `RERANK_SCORE_THRESHOLD` | 0.10 |
| Chunk 长度上限（字符） | `CHUNK_SIZE` | 300 |
| 正文目标重叠（字符，受边界限制） | `CHUNK_OVERLAP` | 30 |

精排请求最多使用查询前 200 个字符、每个候选前 350 个字符。TopN 是精排返回上限，过滤后实际送入模型的片段可能更少。环境变量可以覆盖上表默认值。调整切分参数只影响新入库的文档，已有向量和分块不会自动更新。复现时请使用独立空库重新导入相同资料。

**参数选择**　固定模型与检索实现，复用向量和精排分数，回放 31,240 组配置。按证据齐全率、证据覆盖率、片段相关性及无答案题的上下文开销综合选参。上表是本项目选定的默认值。参数回放与整套问答验收分开统计。[参数对照与取舍](evaluation/v21-results.md)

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

以下命令在项目根目录运行。容器使用 Python 3.13。本地运行需要 Python 环境、`requirements.txt` 中的依赖，以及已启用 `vector` 扩展的 PostgreSQL。首次配置时从 `.env.example` 创建本地 `.env`，保管好 API Key、数据库密码和 JWT 签名密钥。Git 忽略本地 `.env`。构建镜像时也排除环境文件。

| 用途 | 本地配置 |
|---|---|
| 聊天和向量 | `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`CHAT_MODEL`、`EMBEDDING_MODEL`。地址需支持项目使用的 OpenAI 兼容接口。 |
| 精排 | `RERANKER_API_URL`、`RERANKER_API_KEY`、`RERANKER_MODEL`。 |
| 数据库 | `DB_HOST`、`DB_PORT`、`DB_USER`、`DB_PASSWORD`、`DB_NAME`。Compose 内部主机名为 `db`，数据库端口使用 5432。 |
| 认证和跨域 | `SECRET_KEY` 使用独立的高强度随机值。令牌有效期见 `ACCESS_TOKEN_EXPIRE_MINUTES`，前端来源见 `CORS_ALLOW_ORIGINS`。 |
| 外部工具 | `AMAP_WEB_KEY` 用于天气。公网搜索需要有效的 `TAVILY_API_KEY`。该项可留空，调用时会返回配置错误。 |

首次配置时可在 PowerShell 中执行以下命令，已有配置会保留。

```powershell
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

打开 `.env` 填写模型地址、聊天模型名、聊天与向量 API 密钥、精排密钥、数据库密码和 JWT 签名密钥。聊天模型需支持工具调用与流式输出，向量维度须与 `Vector(1024)` 一致。保留 `AMAP_WEB_KEY` 配置行，使用天气功能时填入有效密钥。当前模型、向量与精排请求可能向外部服务发送问题或文档片段，检索日志也可能含正文摘要。演示请使用虚构资料。

### 本地运行

配置好本地 PostgreSQL 和模型环境变量后，可在项目的 Python 环境中运行以下命令。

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

数据库使用当前 Compose 项目下的命名卷 `postgres_data`。首次初始化空数据目录时，PostgreSQL 执行挂载的 `docker/init.sql` 启用 pgvector。应用启动时，SQLAlchemy 根据 `models.py` 调用 `create_all` 创建缺失的表，新建的 `documents` 包含用户外键和索引。`create_all` 只创建缺失的表，已有旧表的结构升级需要单独迁移。普通停止保留数据卷。独立验收需使用独立项目、卷、网络以及绑定到回环地址的空闲测试端口。

已有文档表可在确认连接目标后，用 psql 自动提交模式一次执行 [全文索引增量 SQL](migrations/002_add_documents_search_index.sql)。它只新增 GIN 表达式索引。建索引期间可继续使用原表，执行中断后应检查同名索引的有效状态。新建库由 ORM 建立相同索引。升级前的 Chunk 缺少分词词项，继续参加向量召回。仅需为指定资料支持关键词匹配时，可由资料所有者通过原上传入口重新上传该文件。


### 打开演示界面

后端在默认端口 8000 启动后，另开 PowerShell。在项目根目录执行以下命令，只提供演示页面，避免通过静态服务公开包含 `.env` 的项目根目录。

```powershell
$uiDir = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
Copy-Item -LiteralPath .\web_ui.html -Destination $uiDir.FullName
python -m http.server 3000 --bind 127.0.0.1 --directory $uiDir.FullName
```

1. 打开 `http://127.0.0.1:3000/web_ui.html`，注册并登录测试账户。页面会从公网 CDN 加载 Markdown 渲染库。
2. 上传 [测试 TXT](tests/fixtures/rag_eval/rag_eval_basic.txt)，提问“紫色工单关闭前需要哪两类人员完成什么操作？”
3. 对照资料检查回答是否包含“客服主管”“合规专员”和“双签”，并查看引用文件名。再问“我上传了哪些文件？”检查知识库概览。

若已有本机专用演示环境，`compose.demo.yaml` 使用私有 `.env.demo` 和回环端口 58800。它依赖特定镜像与卷，首次安装请使用默认 Compose。连接此演示环境时，需将临时目录中页面的 `BACKEND_BASE_URL` 改为 `http://127.0.0.1:58800`，并允许上述页面来源。示例中的端口 3000 是前端端口。

## 主要 HTTP 接口

| 用途 | 接口 |
|---|---|
| 注册、登录 | `POST /api/auth/register`、`POST /api/auth/login` |
| 文件管理 | `POST /api/knowledge/upload`、`GET /api/knowledge/documents`、`DELETE /api/knowledge/documents/{file_name}` |
| 发起流式会话 | `POST /api/chat/completions` |
| 历史会话 | `GET /api/chat/sessions`、`GET /api/chat/history/{session_id}`、`DELETE /api/chat/sessions/{session_id}` |

登录后使用 Bearer JWT 访问知识库和会话接口。知识库工具的调用参数由后端校验，用户 ID 来自认证依赖。

## 测试与复核范围

- **离线回归**　运行 `python -B -m unittest discover -s tests -v`。测试覆盖解析、用户过滤、工具调用与流式结束等行为。
- **120 题验收**　仓库提供[分项统计](evaluation/v21-120.csv)及[评审方法和题型对照](evaluation/v21-results.md)。这批完整题库、评审脚本及逐题回答未随仓库发布，无法只靠公开脚本重跑本表。
- **早期 40 题基线**　[问题集](evaluation/rag_evaluation_questions.csv)配套[五份虚构资料](tests/fixtures/rag_eval/)和[资料清单](evaluation/fixtures_manifest.md)。先用独立测试账号上传这五个文件，再运行 `python evaluation/run_rag_baseline.py --questions Q001`，按提示登录。调用在线模型可能产生费用。结果写入 `evaluation/rag_baseline_results.csv`，已有同名文件时脚本会询问是否覆盖。
- **已知边界**　历史测试中，Q027 的一种自然语言改写未能稳定通过。公网搜索已验证工具分发和模拟请求，尚未完成有效 Tavily 密钥下的真实成功路径验收。扫描件 OCR 和通用 PDF 表格识别尚未实现。

# MinerU Uploader

基于 **FastAPI** 的本地文档上传服务：把本地文件上传到 [MinerU](https://mineru.net) 解析 API，
轮询任务状态，并下载解析结果（Markdown / 原始 Zip）。项目用 **uv** 管理依赖与运行环境。

## 功能

- 上传本地文件并自动提交 MinerU 解析任务（`POST /api/v1/files/upload`）
- 支持文档中列出的全部格式：
  - Standard（精准解析，需 Token）：PDF、doc、docx、ppt、pptx、png/jpg/jpeg/jp2/webp/gif/bmp、html
  - Agent（免 Token）：PDF、doc、docx、ppt、pptx、xls、xlsx、png/jpg/jpeg/jp2/webp/gif/bmp
- 自动选择通道：有 Token 用 Standard，无 Token 自动降级到 Agent（10MB / 20 页限制）
- HTML 文件自动使用 `MinerU-HTML` 模型；同一批次内自动按模型拆分提交
- **超大 PDF 自动拆分**：超过 200 页的 PDF 在本地按页切块（默认 200 页/块），分别提交并支持合并下载全文
- **合并结果打包下载**：合并 Markdown + 各分块图片打成 Zip，图片链接自动改写
- **一键推送 RAGFlow**：把合并后的 Markdown 直接上传到 RAGFlow 数据集并自动触发解析
- 后台轮询任务状态，前端每 3 秒刷新进度
- 下载 `full.md`、结果 Zip、原始上传文件；记录持久化到 SQLite
- `MINERU_MOCK=1` 本地模拟模式，无需 Token 即可完整跑通上传 → 轮询 → 下载

## 快速开始

```bash
cd MinerU_proj

# 安装依赖（创建 .venv 并生成 uv.lock）
uv sync

# 配置
cp .env.example .env
# 编辑 .env，填入 MINERU_TOKEN（不填则走 Agent 免 Token 通道）

# 启动
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

打开 <http://127.0.0.1:8000> 使用网页界面；API 文档在 <http://127.0.0.1:8000/docs>。

本地没有 Token 时，可以先用 Mock 模式验证整条链路：

```bash
MINERU_MOCK=1 uv run uvicorn app.main:app --port 8000
```

## 配置

所有配置项使用 `MINERU_` 前缀，可写在 `.env` 或环境变量中。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MINERU_TOKEN` | 空 | 精准解析 API Token，[申请地址](https://mineru.net/apiManage/token) |
| `MINERU_MODE` | `auto` | `auto` / `standard` / `agent` |
| `MINERU_BASE_URL` | `https://mineru.net` | API 根地址 |
| `MINERU_DATA_DIR` | `data` | SQLite 与上传文件存放目录 |
| `MINERU_UPLOAD_MAX_MB` | `200` | Standard 单文件大小上限 |
| `MINERU_AGENT_MAX_MB` | `10` | Agent 单文件大小上限 |
| `MINERU_MAX_BATCH_FILES` | `200` | 单次请求文件数上限 |
| `MINERU_AUTO_SPLIT_PDF` | `1` | 是否自动拆分超过页数限制的 PDF |
| `MINERU_SPLIT_PAGES` | `200` | 拆分后每块的页数（MinerU vlm 限制为 200 页/文件） |
| `MINERU_POLL_INTERVAL` | `5` | 后台轮询间隔（秒） |
| `MINERU_REQUEST_TIMEOUT` | `300` | 调用 MinerU 的超时（秒） |
| `MINERU_MOCK` | `0` | 设为 `1` 启用本地模拟 |
| `MINERU_CORS_ORIGINS` | `*` | 允许的跨域来源，逗号分隔 |
| `MINERU_DEFAULT_MODEL` | `vlm` | 默认模型：`vlm` / `pipeline` |
| `MINERU_DEFAULT_LANGUAGE` | `ch` | 默认文档语言 |
| `RAGFLOW_BASE_URL` | `http://127.0.0.1:9380` | RAGFlow 服务地址 |
| `RAGFLOW_API_KEY` | 空 | RAGFlow API Key（设置后启用推送） |
| `RAGFLOW_DATASET_ID` | 空 | 默认推送的数据集 ID |
| `RAGFLOW_AUTO_PARSE` | `1` | 上传后是否立即触发解析 |
| `RAGFLOW_AUTO_PUSH` | `0` | 解析完成后是否自动推送（需设置 dataset） |
| `RAGFLOW_TIMEOUT` | `120` | 调用 RAGFlow 的超时（秒） |
| `RAGFLOW_MOCK` | `0` | 本地模拟 RAGFlow |

## API

### 上传并提交解析

```bash
curl -X POST http://127.0.0.1:8000/api/v1/files/upload \
  -F "files=@demo.pdf" \
  -F "files=@report.docx" \
  -F "provider=auto" \
  -F "model_version=vlm" \
  -F "language=ch" \
  -F "enable_formula=true" \
  -F "enable_table=true" \
  -F "is_ocr=false" \
  -F "page_ranges=1-50" \
  -F "extra_formats=docx,html"
```

请求字段：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `files` | 是 | 可重复，支持多文件；单次最多 200 个 |
| `provider` | 否 | `auto`（默认）/ `standard` / `agent` |
| `model_version` | 否 | `pipeline` / `vlm`，HTML 自动改为 `MinerU-HTML` |
| `language` | 否 | `ch`、`en`、`japan`、`korean`、`latin` 等 |
| `is_ocr` | 否 | 是否启用 OCR，默认 `false` |
| `enable_formula` / `enable_table` | 否 | 公式 / 表格识别，默认 `true` |
| `page_ranges` | 否 | 如 `1-10`、`2,4-6`；Agent 模式仅支持单段 |
| `extra_formats` | 否 | `docx,html,latex`，仅 Standard |

响应示例：

```json
{
  "provider": "standard",
  "batches": ["2bb2f0ec-a336-4a0a-b61a-241afaf9cc87"],
  "tasks": [
    {
      "id": "8f1c...",
      "provider": "standard",
      "file_name": "demo.pdf",
      "state": "submitted",
      "markdown_url": "/api/v1/tasks/8f1c.../markdown",
      "result_url": "/api/v1/tasks/8f1c.../result",
      "source_url": "/api/v1/tasks/8f1c.../source"
    }
  ]
}
```

### 任务接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/v1/tasks?limit=50&state=done` | 任务列表 |
| `GET` | `/api/v1/tasks/{id}?refresh=true` | 任务详情，可立即向 MinerU 查询 |
| `POST` | `/api/v1/tasks/{id}/refresh` | 手动刷新状态 |
| `GET` | `/api/v1/tasks/{id}/markdown` | 下载解析后的 Markdown |
| `GET` | `/api/v1/tasks/{id}/result` | 下载原始结果（Standard 为 zip，Agent 为 md） |
| `GET` | `/api/v1/tasks/{id}/source` | 下载上传的原文件 |
| `DELETE` | `/api/v1/tasks/{id}` | 删除任务记录及本地文件 |
| `GET` | `/api/v1/groups/{group_id}` | 查看拆分组的整体状态 |
| `GET` | `/api/v1/groups/{group_id}/markdown?refresh=true` | 合并下载该组所有分块的 Markdown |
| `GET` | `/api/v1/groups/{group_id}/result` | 下载合并 Zip（full.md + images + 分块 md） |
| `POST` | `/api/v1/groups/{group_id}/ragflow` | 把合并 Markdown 推送到 RAGFlow |
| `POST` | `/api/v1/tasks/{id}/ragflow` | 把单个任务 Markdown 推送到 RAGFlow |
| `GET` | `/api/v1/ragflow/config` | RAGFlow 配置状态 |
| `GET` | `/api/v1/ragflow/datasets` | 代理列出 RAGFlow 数据集 |
| `GET` | `/api/v1/ragflow/pushes` | 推送历史记录 |
| `GET` | `/api/v1/formats` | 支持的格式、限制与当前模式 |
| `GET` | `/api/v1/health` | 健康检查 |

任务状态：`submitted` → `pending` → `running` → `converting` → `done` / `failed`。
上传失败或解析失败时 `err_msg` 会给出原因。

## 工作流程

```text
本地文件
  │  POST /api/v1/files/upload
  ▼
校验扩展名 / 大小 / 通道
  │  Standard: POST /api/v4/file-urls/batch  → PUT 签名 URL
  │  Agent:    POST /api/v1/agent/parse/file  → PUT 签名 URL
  ▼
SQLite 记录任务，后台轮询
  │  Standard: GET /api/v4/extract-results/batch/{batch_id}
  │  Agent:    GET /api/v1/agent/parse/{task_id}
  ▼
done → 下载 full.md / zip（或直接代理下载）
```

- Standard 的 `model_version` 是批级参数，因此 HTML 文件会与其他文件拆成不同批次提交。
- Agent 通道一次只提交一个文件，服务内部会循环处理多文件请求。
- 若未配置 Token，`provider=auto` 自动使用 Agent，超过 10MB 或 20 页会返回明确的 400/解析失败信息。

## 项目结构

```
.
├── app/
│   ├── config.py         # pydantic-settings 配置
│   ├── db.py             # SQLite 任务表
│   ├── formats.py        # 支持的扩展名与限制
│   ├── main.py           # FastAPI 应用工厂 + lifespan
│   ├── mineru.py         # MinerU Standard / Agent / Mock 客户端
│   ├── poller.py         # 后台状态轮询
│   ├── schemas.py        # 响应结构
│   ├── utils.py          # 文件名、Markdown 解压工具
│   └── routers/          # upload / tasks / meta 路由
├── static/index.html     # 单页上传界面
├── tests/test_app.py     # Mock 模式端到端测试
├── Dockerfile
├── pyproject.toml
└── .env.example
```

## 测试

```bash
uv run pytest -q
```

测试使用内置 Mock 客户端，不访问真实 MinerU。

## 部署

### 直接运行

```bash
uv sync --no-dev
MINERU_TOKEN=xxx uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

生产环境建议放在 Nginx / Caddy 之后，并配置 HTTPS。

### systemd

```ini
[Unit]
Description=MinerU Uploader
After=network.target

[Service]
WorkingDirectory=/opt/MinerU_proj
EnvironmentFile=/opt/MinerU_proj/.env
ExecStart=/opt/MinerU_proj/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=always
User=www-data

[Install]
WantedBy=multi-user.target
```

### Docker

```bash
docker build -t mineru-uploader .
docker run -d -p 8000:8000 \
  -e MINERU_TOKEN=your-token \
  -v $(pwd)/data:/data \
  --name mineru-uploader mineru-uploader
```

## RAGFlow 集成

解析完成后可以把合并后的 Markdown 直接推进 RAGFlow 数据集，并自动触发解析。

1. 在 RAGFlow 中创建数据集，记下 dataset id（数据集 URL 中可见）。
2. 在 RAGFlow 页面右上角「API」处获取 API Key。
3. 配置环境变量：

```bash
RAGFLOW_BASE_URL=http://127.0.0.1:9380
RAGFLOW_API_KEY=ragflow-xxxxxxxx
RAGFLOW_DATASET_ID=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
RAGFLOW_AUTO_PARSE=1
```

推送到 RAGFlow：

```bash
# 推送整个拆分合并后的 Markdown（推荐）
curl -X POST http://127.0.0.1:8000/api/v1/groups/{group_id}/ragflow \
  -H "Content-Type: application/json" \
  -d '{"dataset_id":"你的数据集ID","file_name":"Go 每日一库.md","parse":true}'

# 推送单个任务
curl -X POST http://127.0.0.1:8000/api/v1/tasks/{task_id}/ragflow \
  -H "Content-Type: application/json" -d '{}'
```

行为说明：

- 只有组内所有分块状态都是 `done` 才允许推送，否则返回 `409` 并列出未完成的分块。
- 上传到 RAGFlow 的是**合并后的单个 Markdown 文档**；`parse=true` 时调用 `POST /api/v1/datasets/{dataset_id}/chunks` 立即开始解析（若数据集使用 ingestion pipeline，会自动回退到 `POST /api/v1/documents/ingest`）。
- 设置 `RAGFLOW_AUTO_PUSH=1` 并配置 `RAGFLOW_DATASET_ID` 后，一组分块全部解析完成会自动推送，无需手动调用；同一组只推送一次。
- `dataset_id` 不传时使用 `RAGFLOW_DATASET_ID`。
- 每次推送都会写入 `ragflow_pushes` 表，可通过 `GET /api/v1/ragflow/pushes?group_id=...` 查询 `document_id` 和状态。
- 需要 RAGFlow 1.0+ 的接口（`/api/v1/datasets/{id}/documents`、`/api/v1/datasets/{id}/chunks`）；旧版上传接口路径一致。
- 没有 RAGFlow 环境时可设置 `RAGFLOW_MOCK=1`，用内置模拟客户端验证流程。

## 说明与限制

- MinerU 单文件上限 200MB / 600 页（Standard），10MB / 20 页（Agent）；**vlm 模型实际限制为 200 页/文件**。本服务会自动把超长 PDF 拆成 200 页一块，每块一个任务，全部完成后可通过 `/api/v1/groups/{group_id}/markdown` 合并下载。
- 合并后的 Markdown 只拼接文本；图片等资源保留在各分块的原始 Zip 中。`GET /api/v1/groups/{id}/result` 会打包合并 `full.md`、`images/` 与各分块 Markdown（图片链接已改写为 `images/partN_xxx`），可直接下载或交给下游系统。
- Agent 通道不输出 Zip，只有 Markdown，因此 `result` 接口会直接返回 `.md`。
- 上传到 MinerU 的签名 URL 有效期为 24 小时；本服务会立即上传，无需关心。
- 原文件与任务记录保存在 `MINERU_DATA_DIR`，请定期清理或挂载持久卷。
- `MINERU_MOCK=1` 仅用于本地演示与测试，结果由内置假数据生成。

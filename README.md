# acuven_chatbot

Acuven 的 WhatsApp AI 客服。同一份代码跑两个实例：

| 实例 | `CHATBOT_ENV` | 是什么 |
| --- | --- | --- |
| Demo | `demo` | 给客户看的行业演示：多个行业机器人、实时展示工具调用的导演台、行业后台、工作台与关联 CRM |
| 生产 | `production` | Acuven 自己的客服（以后是多租户）。只有 WhatsApp，没有导演台与行业后台；2026-12-25 部署，还没有接客服号 |

`CHATBOT_ENV` 没有默认值，不设拒绝启动；只属于 Demo 的设置出现在生产实例上也拒绝启动。两个实例的区别见 [docs/product/DESIGN.md](docs/product/DESIGN.md) 第 4 节。

## 数据流

顾客的消息经 Meta 进到本系统服务器，需要 AI 时发给 Anthropic 生成回复，语音发给 OpenAI 转成文字；对话记录存在服务器的 MySQL，最近的对话记忆存在 Redis。两个实例存什么、存多久、给谁看不一样，各有一份说明（中英文）：

- **Demo 实例**：[docs/data-flow-pdpa.md](docs/data-flow-pdpa.md)（[English](docs/data-flow-pdpa.en.md)）。对话记录目前不自动删除；还经过 ERP、CRM 与工作台。
- **生产实例**：[docs/data-flow-production.md](docs/data-flow-production.md)（[English](docs/data-flow-production.en.md)）。对话记录按租户的保留期删除，默认 12 个月；用量记录一直保留；同事在手机 App 里回复；还没打开的几样（网页聊天窗口、存原件、工作台等）打开之前先改这份说明。

对外的隐私页是 `frontend/src/pages/Privacy.tsx`，内容来自 Demo 的那份说明。

## 技术栈与目录

FastAPI + Redis + MySQL（Alembic 管迁移），前端 Vite + React + TypeScript，Docker 部署。

| 目录 | 内容 |
| --- | --- |
| `backend/` | 后端：`app/`（代码；嵌在网站上的聊天窗口也在这里，`app/widget/`，由后端直接提供）、`migrations/`、`tests/`、`.env.example`（每个设置的说明） |
| `frontend/` | Demo 的前端：导演台、行业后台、工作台、运营者网页聊天、隐私页；生产实例现在不部署它 |
| `deploy/` | 部署脚本、健康检查、生产实例的环境模板 `production.env.example` |
| `docs/` | 设计（`product/`）、视觉稿（`design/`）、配置步骤、数据流说明、任务清单 `TODO.md` |
| `scripts/acceptance/` | 工作台的浏览器验收脚本 |
| `.platform/` | OpenClaw 接入契约（`project_id` 是 `chatbot`） |

compose 文件：`docker-compose.yml` 是本机开发用的，`docker-compose.prod.yml` 是 Demo 实例的（名字是历史原因），`docker-compose.production.yml` 是生产实例的。

## 本机开发

1. 把 `backend/.env.example` 复制成 `backend/.env`，填上要用的密钥（`CHATBOT_ENV=demo` 已写好）。
2. `docker compose up --build`：起本机的 MySQL、Redis、后端（先跑迁移）与前端；后端在 8000 端口，前端在 8080。
3. 后端检查（在 `backend/` 下）：`python -I -m ruff check .`；`python -m pytest -q -m "not integration"`。要真实 MySQL 的测试标了 `integration`，在 CI 里跑。
4. 前端（在 `frontend/` 下）：`npm ci`、`npm run build`、`npm run test:pages`（页面测试用本机装好的 Chrome）。

## 部署

`master` 受保护，改动走 PR、squash 合并。合并到 `master` 即按提交 SHA 部署：先 Demo、健康检查通过后再部署生产实例，`/health` 报出该 SHA 才算成功（`.github/workflows/deploy.yml`）。

## 怎么在这个仓库里工作

规矩写在 [CLAUDE.md](CLAUDE.md)（与 [AGENTS.md](AGENTS.md) 内容相同）：任务编号、合并分工、设计闸门、密钥不进仓库。本仓库是公开仓库，不提交任何凭据与客户数据。

配置步骤：[docs/workbench-setup.md](docs/workbench-setup.md)（工作台与对话分配）、[docs/crm-link-setup.md](docs/crm-link-setup.md)（关联 CRM）。

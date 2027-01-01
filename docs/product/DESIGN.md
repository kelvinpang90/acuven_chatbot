# 顾客侧 AI Chatbot：设计

> 版本：0.5｜2026-12-27｜状态：**0.5 只改计费与模型调用，照 Kelvin 2026-12-27 的决定改写**；0.4 为 Kelvin 2026-12-10 批准（随 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md)）；0.3 为 Kelvin 2026-12-07 批准（随 [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 一起）。0.2 为 Kelvin 2026-11-26 批准；待决定问题 Q-01～Q-27 同日全部按推荐答复（[OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) §3）。任务登记另行进行。
>
> 需求见 [REQUIREMENTS.md](REQUIREMENTS.md)（R-x.y、N-x），接入契约见 [SUPPORT_CONTRACT_V1.md](SUPPORT_CONTRACT_V1.md)，待决定问题与答复见 [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md)（Q-nn）。文中「现状」都指 2026-11-26 `origin/master`（`af6289f`）与 `acuven_aichat` 当前代码，给出文件与行号的地方按当时核对。
>
> 写法约定：文中「建议」随本组文档 2026-11-26 批准生效；引用 Q-nn 的地方即指该问题的答复（全部按推荐）。
>
> **0.3 改了什么**：自带工作台的对话分配，需求见 [REQUIREMENTS_ASSIGNMENT.md](REQUIREMENTS_ASSIGNMENT.md)，设计见 [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md)（都是 Kelvin 2026-12-07 批准）。本文按那份设计第 13 节改了 §3、§5.1、§5.4、§8.1～§8.4、§11、§12 的阶段 2 一行与 §13 的 CHAT-020、CHAT-021 两行，其余不变；每个渠道选一种接手方式不变。
>
> **0.4 改了什么**（随 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) 2026-12-10 批准）：CRM 不再是接手方式，改为渠道上的「关联 CRM」，回复只在工作台（Kelvin 2026-12-09 定）。本文按那份设计第 10 节改了 §2、§4 表里的 CRM 一行、§5.5、§8.1、§8.2、§8.3、§8.4 与 §12 的阶段 2、3 两行，其余不变（§1 的图与 §13 照旧：切换前 CRM 收件箱通道仍在）。
>
> **2026-12-24 加了标注**（CHAT-TASK-132，[DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 14 节 W-21）：§8.4 末尾、§12 阶段 2 一行各加一句，标出哪些已经做完、哪些还没做。只加标注，没有改任何决定与原文的意思，也不改版本与批准。
>
> **2026-12-25 改准现状**（登记 CHAT-TASK-152～154 时，[DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) 第 10 节）：Demo 的演示号已改成工作台并关联 CRM，§1 的图、§2、§4 表里的 CRM 一行、§5.5、§8.1、§8.3 里「过渡期保留」的说法改成现在的样子。不改任何决定，也不改版本与批准。
>
> **2026-12-27 再改准现状**（CHAT-TASK-152～159 上线后）：§2、§4 表里的 CRM 一行、§5.5、§8.1、§8.2、§8.3 里「待删」「由某任务删」的说法改成已经删掉的样子。不改任何决定，也不改版本与批准。
>
> **0.5 改了什么**（2026-12-27）：Kelvin 定所有 Acuven 产品都经 `ai_billing_hub` 的标准接口调用 AI，Chatbot 第一个接。依据是 `ai_billing_hub` 的 `docs/design/AI-STANDARD-INTERFACE.md`（设计 v7，2026-12-27 经它的设计闸门由独立审查批准；方向与它第 10 节的 4 项是 Kelvin 定的）与它的 ADR-0023。改了 §1 的图、§2 与 §4 表里的计费一行、§5.1 图里的 `billing_link`、§5.3、§6 的自托管一行、§10、§11 的一条、§12 的阶段 2、3 两行与 §14 的一行。**还没有实现**：现在仍由 Chatbot 直接调用模型。

---

## 1. 总览

```
                    ┌──────────────────────────── 同一镜像 ────────────────────────────┐
  顾客 ── WhatsApp ─┤                                                                   │
  顾客 ── 网页窗口 ─┤  入站 → 渠道解析(租户) → 白名单/管理指令 → 接手状态 → 机器人回复   │
                    │                              │                │                  │
                    │                    人工接手通道(二选)     能力调用(接入契约)       │
                    │                   ├ 手机 App 回音         ├ 本地工具(仅 Demo)      │
                    │                   └ 自带工作台            └ 业务系统(网店/CRM/…)   │
                    │                     (可关联 CRM)                                   │
                    │                              模型调用 → ai_billing_hub → Anthropic │
                    └───────────────────────────────────────────────────────────────────┘
        Demo 实例：CHATBOT_ENV=demo（chatbot.acuventech.com，行业演示 + 网店样板）
        生产实例：CHATBOT_ENV=production（aicustomer.acuventech.com，Acuven 租户起步）
```

核心变化只有三件：

1. **从「一个号、一套凭据、一组 JSON 机器人」变成「租户 → 渠道 → 机器人」**，入站先按渠道找到租户再往下走（§5）。
2. **能力从「本仓库里写死的 ERP/CRM 客户端」变成「业务系统按契约声明、租户打开」**（§7、契约）。现有写死的客户端只留在 Demo 实例，阶段 3 逐步换掉。
3. **人工接手从「导演台 + CRM」两处各写一套，变成一个状态机 + 可替换的接手通道**（§8），aichat 的回音接管是其中一个通道。

## 2. 两份代码的能力对照

| 能力 | `acuven_chatbot`（原 `ai_chatbot_demo`，现状） | `acuven_aichat`（现状） | 合并后 |
| --- | --- | --- | --- |
| Webhook 验签 | `X-Hub-Signature-256`，单个 app secret | 同左，secret 为空一律拒绝 | 按渠道所属 Meta App 的 secret 验（§5.2） |
| 去重 | 进程内存，要求单进程（`session_store.py`） | Redis `SET NX`，600 秒 | 用 aichat 的 Redis 做法，键加实例前缀 |
| 每号每日限额 | 进程内存 | 无 | 移到 Redis，按渠道配置 |
| 识别发送方 | 手机号，无号时 BSUID | 手机号 | 沿用 demo（含 BSUID） |
| 多号码 | 无：入站不读 `metadata.phone_number_id`，发送读 `settings.whatsapp_*` | 无：单号，按 `pnid` 过滤 | 按 `phone_number_id` 路由到渠道 |
| 机器人 | 5 个行业 JSON，菜单选择，可指定模型、工具 | 1 个，提示词硬编码 + `company.json` | 租户的机器人配置；Demo 仍可菜单选 |
| 模型调用 | 异步，tool runner 最多 8 轮，prompt cache | 同步，单轮，600 tokens | 用 demo 的 `services/llm.py` |
| 工具 | ERP、CRM、行业本地后端、转人工，写操作的「先问顾客」只写在说明里，无幂等键 | 无 | 本地工具只在 Demo；新能力走契约（§7） |
| 媒体 | 图片、语音转写、PDF、文件 | 只文本，其它回「请打字」 | 沿用 demo |
| 会话存储 | Redis `chat:user:{号}`，7 天，20 轮上下文 | Redis `aichat:history:{pnid}:{号}`，40 条，24 小时 | 键加渠道维度（§9） |
| 对话记录 | MySQL `chat_messages`/`tool_calls`/`model_usage`（无租户字段） | 无（只有原始同步数据落盘） | MySQL 对话表加租户、渠道（§9） |
| Coexistence | 无 | 订阅 `smb_message_echoes`、`history`、`smb_app_state_sync`，同步字段在号码过滤与白名单之前处理 | 搬入（§3） |
| 人工接手 | 关键词、转人工工具、导演台、CRM 回复；状态在用户档案里，空闲 24 小时 | 回音 → `auto`（24 小时滑动）、`#hold`（30 天）、`#bot` 交还 | 合成一个状态机（§8） |
| 管理指令 | 无（导演台是网页） | `ADMIN_PHONES` 发 `#list`/`#hold`/`#bot` | 搬入，按渠道配管理号码 |
| 白名单 | 无（demo 对所有人开放） | `AI_REPLY_ALLOWLIST`：空=不回，`*`=所有人 | 搬入，按渠道配；Demo 渠道配 `*` |
| 原始数据落盘 | 无 | `{field}-{日期}.jsonl`，无保留期 | 搬入，加保留期（§11） |
| CRM 对接 | J-04：签名事件推送、CRM 回复、模板（`crm_events.py`、`internal_crm.py`） | 无 | Demo 2026-12-25 已切换：改为「关联 CRM」，留下推送、负责人通知与登录令牌；CRM 回复与模板的部分已由 CHAT-TASK-153、154 删除（[DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md)） |
| 导演台、演示数据重置、行业后台 | 有 | 无 | 只在 Demo 实例（§4） |
| 网页聊天 | 只给运营者：要导演台令牌、按手机号冒充顾客（`routers/chat.py`） | 无 | 新增可嵌入聊天窗口（契约 §8）；运营者网页聊天只在 Demo |
| 计费 | 本地按硬编码美元单价估算，不上报 | 无 | 经 `ai_billing_hub` 调用模型，用量由它记（§10） |
| 部署 | GHCR + SSH，主机锁；健康检查不报 SHA；无 CI 测试；无 `.platform/` | GHCR 私有镜像；健康检查报 `GIT_SHA` | 按模板补齐（§12 阶段 0） |

## 3. 从 aichat 搬什么、不搬什么

| 搬 | aichat 现状（`acuven_aichat/app/`） | 合并后落点 | 按什么打开 |
| --- | --- | --- | --- |
| Coexistence 同步字段处理 | `coexistence.py`、`routers/whatsapp_webhook.py:71-82` | WhatsApp 入站的一个分支：同步类变更先于号码过滤与白名单处理 | 渠道 `coexistence=true` |
| 回音接管 | `handover.py`、`session_store.py:146-183`；自回音防护 `aichat:sent:{wamid}` | 接手通道「手机 App 回音」（§8.3）；状态并入统一状态机 | 渠道 `coexistence=true`；选了别的接手方式时也照样生效（Q-27） |
| 管理指令通道 | `admin.py`：`#list`、`#hold <编号或号码>`、`#bot <编号或号码>`；最近会话 ZSET | 渠道的管理指令处理，判断在白名单之前 | 渠道 `admin_phones` 非空 |
| 白名单 | `config.py:55-66,86-93`；白名单外不写历史、不改状态 | 渠道 `reply_allowlist` | 每个 WhatsApp 渠道都有（Demo 渠道配 `*`） |
| 历史落盘 | `coexistence.py:38-49`：`/data/coexistence/{field}-{YYYYMMDD}.jsonl`，写失败回 500 让 Meta 重投 | 同样落盘，目录按实例与渠道分；加保留期清理（Q-16） | 渠道 `coexistence=true` |
| 接入脚本 | `scripts/onboard.py`：`exchange`（换 token、订阅 WABA）、`sync`（触发同步）、`check` | 运营命令：写入渠道记录与加密凭据（§5.4） | 运营者手动执行 |
| 公司知识 | `data/company.json`、`services/llm.py:26-54` 的提示词 | Acuven 租户的机器人配置，**存库不进仓库**（R-8.3） | — |

**不搬**：aichat 的 `services/llm.py`（同步单轮，demo 的更完整）、`services/whatsapp.py`（demo 已有发送、媒体、Markdown 处理）、`session_store.py` 里与 demo 重复的历史与去重实现（只取它的 Redis 去重做法）。aichat 的需求文档里列了但没实现的（出站节流、写 CRM 线索、多人分配、媒体理解、客服后台）不在搬运范围；其中媒体理解合并后自动具备，客服后台由阶段 2 的工作台承担，多人分配阶段 2 在工作台里新做（[DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md)）。

**aichat 归档时点**：建议在阶段 1a 上线、Acuven 客服在生产实例跑稳后归档（README 指向新仓库）；归档前 `aicustomer.acuventech.com` 的 VPS 容器停用、域名改指生产实例。aichat 的 Meta App（`Acuven Customer Service`，Embedded Signup 配置已建）沿用为生产实例的 App（Q-22）。

## 4. 实例与 Demo 开关

照 Stock Core 的写法（`acuven_stock_core/docs/CONTRACT_V1.md` §6.1）：

- **`CHATBOT_ENV=demo|production`**，启动时读，运行中不能改；库里 `chatbot_instance` 表记一份，两者不一致就拒绝启动、拒绝迁移。没有默认值：不设拒绝启动（防止生产实例忘了设而以 Demo 方式运行）。
- 下表「只在 Demo」的功能，在 `production` 下**不挂路由、不注册工具、不跑任务**；对应配置项在 `production` 下被设置时拒绝启动（R-7.3）。

| 功能 | 现状位置 | 实例 |
| --- | --- | --- |
| 五个行业机器人与菜单选择 | `bots/data/*.json`、`whatsapp_webhook.py` `_send_bot_list` | 仅 Demo |
| 行业本地后端与 `/admin` | `verticals/`、`tools/local.py`、`tools/food.py`、`tools/realestate.py` | 仅 Demo |
| 直连 ERP/CRM 的工具（邮箱密码换 JWT，全局账号） | `tools/erp.py`、`tools/crm.py`、`services/erp_client.py`、`services/crm_client.py` | 仅 Demo，阶段 3 换成契约后删除 |
| 导演台：SSE、工具总开关、故障演练、自动演示、演示摘要、历史 | `routers/console.py`、`console/` | 仅 Demo |
| 运营者网页聊天（按手机号冒充顾客） | `routers/chat.py` 的 `/api/chat/*` | 仅 Demo |
| 现有前端：导演台、行业后台 `/admin`、运营者聊天页 | `frontend/src/pages/` | 仅 Demo；生产实例不部署现有前端容器，网页聊天窗口在 1b 另做 |
| 演示数据种子与每晚重置 | `tasks/seed_*.py`、`tasks/cleanup.py` | 仅 Demo（H-01） |
| 零售机器人「手机号即身份」查 ERP | `tools/erp.py:363-412` | 仅 Demo，与 B-05 的冲突见 Q-09 |
| CRM 收件箱（J-04） | `crm_events.py`、`internal_crm.py`（原来还有 `crm_send.py`、`crm_templates.py`） | 两个实例都有，Demo 里接 `acuven_crm_demo`。2026-12-25 切换后不再是接手通道：`crm_send.py`、`crm_templates.py` 已由 CHAT-TASK-153 删除，`crm_events.py` 留作「关联 CRM」的推送，`internal_crm.py` 只留负责人通知；阶段 3 前「关联 CRM」只在 Demo 实例（[DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) L-2） |
| 企业微信渠道、已停用网关入口 `/internal/whatsapp/inbound` | `routers/wecom_webhook.py`、`routers/internal_whatsapp.py` | 网关入口删除；企业微信代码保留、仅 Demo（Q-18） |
| Coexistence、回音接管、管理指令、白名单、落盘 | 从 aichat 搬入 | 两个实例都有，按渠道配置 |
| 网页聊天窗口、接入契约、工作台、经 `ai_billing_hub` 调用模型（§10） | 新增 | 两个实例都有 |

**两个实例的部署**（Q-13、Q-14）：

| | Demo 实例 | 生产实例 |
| --- | --- | --- |
| 域名 | `chatbot.acuventech.com`（不变） | `aicustomer.acuventech.com`（aichat 的 Meta App 回调已指向它；1a 停 aichat 容器时切过来，阶段 0 无公网入口，Q-14） |
| Meta App | 现 demo 号所在 App（`Acuven Connect`） | `Acuven Customer Service`（aichat 的 App） |
| Redis | `infra_redis` db16（不变） | 沿用 aichat 的 db17 |
| MySQL | `ai_chatbot`、`ai_chatbot_verticals`（不变） | 新库 `acuven_chatbot`（随仓库名，Q-01） |
| 计费项目 | 内部租户下的 Demo 项目（F-04） | 每个租户按「Chatbot × 模块」（§10） |
| 部署 | 合并到主分支即按 SHA 部署 | 同一工作流、同一 SHA：Demo 先部署并健康检查通过，再部署生产（Q-12） |

## 5. 租户模型

### 5.1 实体

```
tenant ─┬─ meta_app_link ── meta_app（Meta App：app_id、app_secret、verify_token；按实例共用）
        ├─ channel ──────── whatsapp：phone_number_id、waba_id、显示号码、业务 token、coexistence、
        │     │                       reply_allowlist、admin_phones、每日限额、接手方式、核验方式
        │     │             webchat ：site_key、允许的网站、WhatsApp 号码、隐私政策网址、全站每日限额；
        │     │                       接手方式固定为 WhatsApp 链接；身份令牌密钥（新旧两把）等会员身份时再加
        │     └─ bot（一个渠道接一个；Demo 的 demo 号例外：bot_selection=menu）
        ├─ bot ──────────── 人设、知识（文档/结构化 JSON）、模型、语言、sequential_tools、
        │                   可用能力（引用 integration 的能力名）、本地工具（仅 Demo）
        ├─ integration ──── 业务系统：kind、base_url、两个方向的签名密钥（新旧各一把）、
        │                   缓存的能力清单（含版本）、租户对每项能力的开关与收紧
        ├─ handover_config  默认接手方式（渠道未单独配置时用它，Q-03）、工作台账号（阶段 2）
        ├─ billing_link ─── billing 租户 id、每个模块的项目 id 与项目 AI 密钥（§10）
        └─ audit_log ────── 配置变更记录（谁、何时、改了什么；R-3.5）
```

对话（`customer_conversation`）、同事账号、组、类别、分配记录等工作台的实体见 [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 5 节。

字段说明：

- **tenant**：`id`、`name`、`kind`（`internal` / `customer` / `demo`，只影响计费模式与 Demo 校验，R-2.2）、`status`（`active` / `suspended` / `closed`）。`demo` 租户只能存在于 Demo 实例。
- **meta_app**：Meta App 有一个 App 级的 webhook 回调地址；实例里所有经该 App 接入的号码共用它的 `app_secret` 验签。Meta 另有按 WABA 或按号码覆盖回调地址的做法（`override_callback_uri` 一类），本设计未核实，也不依赖它：专属/自托管实例接客户自己的 App（Q-10）；阶段 0～2 每个实例只用自己的 App 级回调。用 Embedded Signup 接入的号码，业务 token 属于这个 App（Acuven 以 Tech Provider 身份持有）。
- **channel**：WhatsApp 渠道的 `phone_number_id` 全实例唯一（入站路由键）；网页渠道的 `site_key` 是公开标识，可以写在网页上。**核验方式**：WhatsApp 渠道记下用哪个已接入系统的哪项核验能力（契约 §6.2），租户接了多个系统时由运营者指定，未指定 = 该渠道不能用需要顾客身份的能力（**2026-12-31 改**：问租户「认会员的那个系统」，先用来信号码，对不上才核验，见 [DESIGN_WHATSAPP_IDENTITY.md](DESIGN_WHATSAPP_IDENTITY.md)）；网页渠道的身份来自宿主系统令牌，核验方式固定为「网页令牌」。第一版匿名、不核验，也没有接手，列与约束见 [DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) 4.1。
- **bot**：现有 `BotConfig`（`bots/registry.py`）的字段原样保留，加 `tenant_id` 与「可用能力」。
- **integration**：每个租户接一个业务系统一条，同一种系统只接一个（表的样子见 [DESIGN_INTEGRATION.md](DESIGN_INTEGRATION.md) 第 4 节）；同一个网店系统被两个租户用，就是两条，各有密钥。

### 5.2 运行时解析

1. **WhatsApp 入站**：按 Meta 推送里 `entry[].changes[].value.metadata.phone_number_id` 找渠道 → 用该渠道所属 Meta App 的 secret 验签。实现上先读出原始 body 里的 `phone_number_id` 再验签，验签通过前不做任何写入；同一请求里出现不属于同一 App 的号码时整批拒绝。找不到渠道的号码：回 200（避免 Meta 重投）、不处理、记日志（N-5）。
2. **网页入站**：按 `site_key` 找渠道 → 校验来源 → 校验身份令牌（契约 §6.1，第一版没有）。来源校验分两层：哪些网站能嵌入由 `frame-ancestors` 挡，接口只收窗口自己同源发来的请求，见 [DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) 第 3 节。
3. 渠道 → 租户 → 机器人 → 「可用能力 = 系统声明 ∩ 租户打开 ∩ 机器人配置」（R-3.3）。
4. **发送**：用渠道自己的 `phone_number_id` 与业务 token，不再读全局 `settings.whatsapp_*`（现状 `services/whatsapp.py:79,85`、`services/whatsapp_media.py:41,45`）。
5. 所有 Redis 键、对话表、用量记录都带渠道（从而带租户）；同一手机号在两个渠道是两个顾客记录（R-2.3）。

### 5.3 存储与密钥

- 配置存在实例自己的 MySQL。新表用 **Alembic** 管理（与模板、网店、Stock Core 一致）；`verticals/` 的 `CREATE TABLE IF NOT EXISTS` 不动；审计三张表由 Alembic 基线迁移接管，`audit.py` 的运行时建表在 CHAT-017 去掉（Q-15）。
- 密钥（业务 token、app secret、签名密钥、`ai_billing_hub` 的项目 AI 密钥、令牌密钥）在库里加密存放（项目 AI 密钥从阶段 3 按租户分开时起；在那之前一个实例一把，放环境变量），主密钥来自环境变量 `CHATBOT_SECRETS_KEY`；支持换主密钥（新旧两把并存期间重新加密）。日志与导出不出现明文。
- 配置读取按请求进行，允许最多几秒的进程内缓存。业务系统的能力开关不用缓存，每次调用之前都从数据库读，保证「收紧立即生效」（R-3.5，[DESIGN_INTEGRATION.md](DESIGN_INTEGRATION.md) I-8）。

### 5.4 配置方式（首期由 Acuven 人员操作，R-8.1）

- 运营命令（容器里执行的 CLI）：建租户、加 Meta App、接入号码（合并 aichat 的 `onboard.py exchange/sync/check`，结果直接写进渠道记录）、加网页渠道、导入机器人配置（从仓库外的文件导入，R-8.3）、加业务系统并拉取能力清单、开关能力、设接手方式。每条命令写 `audit_log`。工作台账号的命令、分配开关与渠道模板的命令见 [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 4.3 节、第 9 节。
- 阶段 4 的客户自助后台调用同一套服务层，不另写一套逻辑。

### 5.5 Demo 租户

Demo 实例迁移时生成：一个 `demo` 租户「行业演示」（demo 号渠道，`bot_selection=menu`，五个行业机器人从 `bots/data/*.json` 导入，白名单 `*`，接手方式工作台 + 导演台：演示号 2026-12-25 由 CRM 收件箱切换过来并关联 CRM，见 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) 第 9 节；种子新建租户时的默认值已由 CHAT-TASK-152 改成工作台）；阶段 1b 再加一个 `demo` 租户「网店样板」。Demo 机器人的 JSON 继续留在仓库（本来就公开、是虚构业务）。

## 6. 三种交付形态

| 形态 | 怎么部署 | 与本设计的关系 |
| --- | --- | --- |
| 多租户 SaaS | 生产实例，多个租户；Acuven 是其中一个 | 默认形态，阶段 1a 起 |
| Acuven 托管专属 | 同一镜像另起一个实例（独立库、Redis、域名），里面一个租户 | 只是多一份部署配置；WhatsApp 号接客户自己的 Meta App（Q-10） |
| 客户自托管 | 客户在自己机器上跑同一镜像与同一版本 | 同上；模型也经 `ai_billing_hub` 调用，客户不自带模型密钥（Kelvin 2026-12-27 改，原为 Q-11 ①）；每套安装用预付费租户、单独建项目；C-14：客户机器不接成 SaaS 租户 |

约束：经 Acuven 的 App 接入的号码，默认 webhook 都到这个 App 的回调地址，也就是 Acuven 的多租户生产实例（§5.1）。所以专属与自托管实例接**客户自己的 Meta App**，直连、不经多租户实例转发（Q-10，与 J-01 停用网关后各自直连的方向一致）；客户自己完成 Meta 的 App 与验证手续，Acuven 人员协助（G-02）。

## 7. 能力、工具与执行

- **两种工具来源**：①本地工具（现有 `tools/*`），只在 Demo；②契约能力，由业务系统的能力清单生成模型工具定义（名称、说明、输入 JSON Schema）。模型看到的工具名就是能力名（契约要求能力名自带系统前缀，如 `shop_order_status`）；同一租户同一种系统只接一个，所以不会撞名。网页窗口这一侧的详细设计见 [DESIGN_INTEGRATION.md](DESIGN_INTEGRATION.md)（Kelvin 2026-12-27 批准），与本节不同的地方以它为准。
- **执行**全部在应用层（E-04）：模型提出调用 → 应用按能力的风险级别与身份要求放行或拦截 → 签名调用业务系统 → 结果回给模型。顾客身份、租户、对话 id、幂等键由应用加进请求，不在模型可填的输入里（契约 §4.3）。
- **风险级别的执行规则**（契约 §5）：
  - 只读：直接执行。
  - 低风险写入：先出确认卡（内容由业务系统的预览接口写），顾客按「确认」才调用，由代码强制（Q-19）；Demo 现有本地工具不变。
  - 需人确认：同样先出确认卡、顾客按了才送出；而且只能「提出」，业务系统返回待确认单号，有权人员在业务系统里确认后回调 Chatbot，再通知顾客（Q-07）。
- **身份要求**：能力 `requires_customer=true` 时，对话没有有效的顾客身份（网页令牌或渠道核验）就不调用，改为引导登录或核验（R-5.2、R-5.3）。
- **失败**：超时（默认 8 秒）、5xx、签名错误都如实告诉模型「系统暂时不可用」，由机器人告知顾客并可转人工；不重试写入，除非同一幂等键（N-7）。
- **现有 Demo 工具的过渡**：零售机器人继续用直连 ERP/CRM 的工具，直到阶段 3 ERP、CRM 按契约提供能力后切换，切换后删除 `services/erp_client.py`、`services/crm_client.py`（契约 §10）。

## 8. 人工接手

### 8.1 一个状态机

同一对话同一时刻只有一个接手状态（R-4.6），字段：`state`（`ai` / `requested` / `human`）、`via`（谁触发：顾客要求、转人工工具、手机 App 回音、CRM 回复（只剩历史行，不再写入）、工作台、导演台、管理指令）、`since`、`last_human_at`、`expires_at`、`hold`。

- **进入**：顾客要人工（现有关键词与 `request_human_help` 工具）→ `requested`；同事任何一次回复（App 回音、工作台、导演台；CRM 收件箱 2026-12-25 起只读）→ `human`，`last_human_at` 更新。
- **计时**：`human` 状态下空闲（距最后一次同事动作）超过 24 小时自动回到 `ai`（现状 `HANDOVER_IDLE_SECONDS`，J-04 D2；aichat 也是 24 小时滑动）。`hold`（管理指令 `#hold`）把期限设为 30 天且不被新回音缩短（aichat `HANDOVER_HOLD_TTL_SECONDS`）。`requested` 的超时沿用现有 `services/handover.py` 的规则，阶段 0 不改行为。
- **退出**：超时；同事交还（工作台「交还」、对话里发 `#bot`、管理指令 `#bot`；CRM 的交还 2026-12-25 起不再用，接口已由 CHAT-TASK-153 删除）；Demo 里访客发 `menu`。
- 状态从现在的用户档案字段（`handover_since`、`handover_active_at`）与 aichat 的 `aichat:handover:{pnid}:{号}` 合成一份，放在 MySQL 的 `customer_conversation` 表里，一段对话一行（[DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) D-1、第 5.8 节）；读不到这一行时不回答这条消息；每次变化发一个内部事件，各通道按需订阅（给 CRM 的 `handover_changed` 由「CRM 订阅者」推，它看渠道是否关联 CRM，不看接手方式，[DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) 6.4）。
- **开了分配的工作台渠道**（R-9.x）：排队时 AI 继续回答；要人工后多久没人接按 R-9.27；接手中也识别顾客要人工。见 [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 6、7 节。

### 8.2 接手通道接口

每个通道实现同一组操作，换通道不改状态机：

| 操作 | 说明 |
| --- | --- |
| `on_requested(conv)` | 顾客要人工时通知该通道（CRM 不是通道，由与接手方式无关的「CRM 订阅者」推事件，见 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) 6.4；工作台：列表里置顶，开了分配的渠道是定组、选人（[DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 7 节）；手机 App：可选给管理号码发提醒） |
| `on_customer_message(conv, msg)` | 接手期间顾客的消息送到该通道 |
| `on_state_changed(conv)` | 状态变化通知 |
| 入站：同事回复 | 通道把同事的回复交给统一的发送路径（带同事标识与幂等键），发送即进入 `human`（J-04 已是这个语义） |

### 8.3 三个实现

| 通道 | 来源 | 说明 |
| --- | --- | --- |
| 手机 App 回音 | aichat | 只对 coexistence 号存在。同事在手机 App 发的消息以回音（`smb_message_echoes`，顾客号码在 `to`）到达，记为同事回复、进入 `human`；自己发出的消息靠 `wamid` 记录排除。回音无条件生效，即使该渠道选的是别的接手方式（Q-27，R-4.3） |
| CRM 收件箱 | 现有 J-04 | **已切换，代码已删**：2026-12-25 起 CRM 不再是接手方式，改为渠道上的「关联 CRM」（只读副本与负责人），回复只在工作台；签名事件推送与 `/internal/crm/owner` 留下。CRM 发回复的四个接口与这条通道已由 CHAT-TASK-152～155 删除，`crm_inbox` 这个取值已由 CHAT-TASK-157 的迁移 0014 去掉。见 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) |
| 自带工作台 | 新增（阶段 2） | 见 §8.4 |
| 网页：只给 WhatsApp 链接 | 新增（网页聊天窗口第一版） | 渠道的接手方式是 `whatsapp_link`，没有接手状态；顾客按按钮改到 WhatsApp 找真人，见 [DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) K-2、D-3。等工作台支持网页渠道再换 |

导演台的接管与回复（`/console/handover`、`/console/reply`）在 Demo 实例里保留，实现上改为调用同一状态机与发送路径；对开了分配的渠道，导演台只读（R-9.16）。

### 8.4 自带工作台的范围

**做**：按租户登录；对话列表（筛选：要人工、接手中、全部）；看完整对话（只含接手方式是工作台的渠道，首期只有 WhatsApp，[DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) D-9、D-24；关联 CRM 的渠道按 CRM 的负责人收窄，[DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) L-4）；接手、回复（文本，WhatsApp 24 小时窗口外按模板白名单）、交还；对话分配（组、类别、自动与手动分配，R-9.x）。核验状态、能力调用记录摘要、需人确认单的状态（只读，确认在业务系统里做，Q-07）等接入契约落地后加。

**不做**（R-4.5，避开 A-15）：工单、状态流转、优先级、SLA、报表、内部备注流转。若以后要做，归属先按 A-15 定。

工作台的账号与登录（租户同事账号、密码与会话、谁能看哪些渠道）与对话分配的设计见 [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md)（Kelvin 2026-12-07 批准）。

（2026-12-24 标注）工作台与对话分配已在 Demo 实例的代码里做完，配置步骤见 [docs/workbench-setup.md](../workbench-setup.md)。

## 9. 对话记录

- **权威记录**：MySQL。现有 `chat_messages`、`tool_calls`、`model_usage`（`services/audit.py:58-117`）加 `tenant_id`、`channel_id`、`customer_ref` 列（迁移把历史行归到 Demo 租户），这就是「同一份对话记录」（R-1.3）；工作台、导出、删除都读这里。
- **模型上下文**：Redis，按渠道分键（`chat:user:{channel_id}:{号或 BSUID}` 一类，具体在阶段 0 的状态层任务里定），保留期沿用现在的 7 天、20 轮；网页渠道是 24 小时（[DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) D-7）。阶段 0 迁移时现有 `chat:user:*` 一次性改名到 Demo 渠道下，避免进行中的 Demo 对话丢失选中的机器人。
- **跨渠道归并**（R-1.4）：`customer_link` 记「某渠道顾客在某次对话里核验为某业务系统顾客」及时间；显示时按租户把核验到同一系统顾客的对话放在一起。核验本身的有效期按对话算（契约 §6.3），归并记录不授予后续对话任何访问。
- **Coexistence 原始数据**：照 aichat 落 JSONL（按实例、渠道、字段、日期分文件），只供排查与将来导入；不进模型上下文。
- 保留期：按租户配置，默认 12 个月；停用本身不触发删除，保留期照常按期删；没到期的留到租户要求删除，提出后 30 天内人工删（Q-16，§11）。只在生产实例上删，`model_usage` 不删，见 [DESIGN_RETENTION.md](DESIGN_RETENTION.md)。网页聊天的对话内容不按保留期删，一直保存（[DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) K-3）。

## 10. 计费与模型调用

> Kelvin 2026-12-27 定，取代原来的「Chatbot 自己调模型、自己上报用量」（E-17 的相应部分、[DESIGN_BILLING_USAGE.md](DESIGN_BILLING_USAGE.md)）。**还没有实现**：现在仍由 Chatbot 直接调用模型，用量只记在本地。

- **怎么调**：模型经 `ai_billing_hub` 的标准接口调用，格式与 Anthropic 官方接口相同；Chatbot 继续用官方 SDK，只换地址与密钥，环境里不再有 Anthropic 密钥。工具仍在 Chatbot 里执行。
- **怎么计量**：用量由 `ai_billing_hub` 从应答里取，Chatbot 不上报，也不持有签名凭据。每次调用带 `feature`，有对话编号时带上。
- **以 `ai_billing_hub` 的 `docs/design/AI-STANDARD-INTERFACE.md` 为准**，本仓库怎么实现见 [DESIGN_AI_INTERFACE.md](DESIGN_AI_INTERFACE.md)：Chatbot 要改的在它的第 2.8 节，等待与重试的规则在第 2.0、2.6 节（等得太短又自动重试会重复收费），错误码在第 2.3 节，语音在第 2.9 节。
- **两种方式互斥**：走标准接口时，已经写好的用量上报必须是关的，否则同一次调用会记两遍；启动前的核对要拒绝两个都开。
- **`ai_billing_hub` 停，AI 就停**：不自动改回直连。调用失败（按规则重试后仍不成）先回致歉话术，同一个对话连续两次失败才转人工。
- **余额用完或被停用**：接口直接拒绝，恢复后自动可用，Chatbot 不用另外查询或同步状态（取代 F-05 对 Chatbot 的要求）。这时回固定话术（不调模型）并转人工（Q-26）。网页渠道第一版没有接手，上面两种情况的转人工都改为给「到 WhatsApp 继续」的链接（[DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) K-2）。只有预付费（`PREPAID`）的客户租户会因余额停用。
- **项目划分**（F-08，`ai_billing_hub` 规格 §141「one project corresponds to one module of one product line」）：产品线 = Chatbot，模块 = 该租户用 Chatbot 服务的那个业务场景。公司客服（不嵌系统）、网店、CRM、ERP、Stock Core 各一个模块；一个租户用了几个就建几个项目、发几把密钥（Q-23）。找不到某个租户的密钥就不调模型，不许用别的租户的。
- **Acuven 自己**：内部租户，`INTERNAL_METERED_ONLY`（只计量不扣费，F-02）下的「Chatbot × 公司客服」项目。内部租户的密钥没有余额上限，不许放到客户机器上。
- **Demo 实例**：内部租户下单独一个「Chatbot × Demo」项目（F-04），网店样板不另拆，用 `feature` 区分（Q-23）。先在 Demo 打开并验收。
- **语音转写**：以后也经 `ai_billing_hub`，另有设计。在那之前 Demo 照旧直连 OpenAI、不计量；不是 Demo 的实例走标准接口后不许有 OpenAI 密钥，所以生产实例要是在转写接口上线之前就切过去，顾客发来的语音听不懂。现在用的 `whisper-1` 2027-02-26 停用，那之前要换掉。
- **还没有定**：生产实例什么时候切、切之前先不先用自己的 Anthropic 密钥；自托管另外还收不收授权费。
- **接第一个付费客户之前**，`ai_billing_hub` 要先完成两件事：部署时 AI 不中断；语音转写经它上线，并在 Demo 验收通过。
- 本地 `console/cost.py` 的硬编码单价只给导演台显示用，不作为计费依据。

## 11. 安全与隐私

- 本仓库公开：真实租户配置与密钥只在库里加密存放（§5.3），仓库只有 Demo 配置（R-8.3、N-1）。
- 服务间签名、令牌、身份规则见契约 §2、§6。
- 生产实例没有导演台，也没有「一把令牌看所有租户」的入口；运营命令需要进容器执行。
- 生产实例的对话保留期、停用租户的删除、顾客要求删除的处理，在 `docs/data-flow-pdpa.md` 的基础上为生产实例另写一份（阶段 1a 上线前），保留期按租户配置，默认 12 个月（Q-16）；按期删除的做法与说明里要写的几句见 [DESIGN_RETENTION.md](DESIGN_RETENTION.md) 第 4、5 节；网页聊天的对话内容例外，永久保存，说明里要写明（[DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) K-3、第 10 节）。公司官网的隐私政策 2026-12-25 起写的是：企业停用后，接入时共享的聊天记录与联系人保留到它要求删除为止，提出后 30 天内删除（在那之前写的是停用本身就要在 30 天内删）；本系统把同一规则用到该租户的全部对话记录。直接联系 Acuven 的顾客要求删除的，也是 30 天内；其他企业的顾客提出的，先转给该企业（官网第 8 节）。这些删除不做成功能（Kelvin 2026-12-25 定），由人工删。官网那一行没有写保留期：落盘文件到期会先删，比官网说的早，生产实例的数据说明里要写明。
- 发给 Anthropic、OpenAI、Meta 的数据范围不变；切到标准接口后（§10），发给 Anthropic 的对话、图片与文件会先经过 `ai_billing_hub`：它不存进库、不写日志，但大的请求会短暂落盘、请求结束即删，对话编号会随用量长期保留；切换之前要写进个人资料说明；业务系统能力返回的个人数据只进本次对话的模型上下文与对话记录。
- 工作台同事账号、登录记录与分配记录的保留与删除见 [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 3 节、第 12 节。

## 12. 分阶段

| 阶段 | 内容 | 前提 | 出口 |
| --- | --- | --- | --- |
| **0 合并** | 改名；按模板补 `.platform/`、CI、按 SHA 部署、健康检查报 SHA；OpenClaw 登记；实例开关；租户数据模型；按渠道路由；搬 aichat 五项；统一接手状态机与通道接口（含手机 App 回音、CRM 收件箱两个通道）；生产实例空跑 | 已满足：本组文档 2026-11-26 批准，相关问题（Q-01、Q-03、Q-04、Q-09、Q-12～Q-16、Q-18、Q-21、Q-22、Q-25、Q-27）同日答复 | Demo 实例行为不变（R-7.4）；生产实例在线（阶段 0 无公网入口，只在容器网络内健康检查，见 Q-14）、白名单为空不回任何人（R-6.2）；健康检查报 SHA；`onboard check` 为 ready |
| **1a Acuven 客服上线** | Acuven 租户与机器人配置（aichat 知识 + 需求里缺的 6 类）；停 aichat 容器、`aicustomer.acuventech.com` 切到生产实例；用 Embedded Signup 接入客服号；回音接管真机验收；白名单从测试号放到 `*`；生产实例隐私文档 | aichat 的 Meta 手续：App Review 结果、Access Verification、设置备用号（以 `acuven_aichat/tasks/todo.md` 为准） | 真机验收通过，客服号对所有人回复 |
| **1b 网店嵌入样板**（与 1a 并行；对接业务系统的部分见 [DESIGN_INTEGRATION.md](DESIGN_INTEGRATION.md)，第一版只有登录会员，不含渠道核验） | Chatbot：网页渠道、可嵌入聊天窗口、身份令牌、契约客户端（清单校验、调用、签名、核验、需人确认回调）；Demo 实例上建「网店样板」租户。网店侧（在 `acuven-shop` 另登任务）：能力清单与调用接口、身份令牌签发、嵌入脚本、渠道核验能力 | 网店需求文档按本契约修订并经 Kelvin 重新批准（网店规则：改需求即须重批），再登记网店侧任务 | 网店 Demo 上：匿名问商品、会员查自己的订单、申请退款经后台批准（R-3.4、R-5.1） |
| **2 工作台、计费** | 自带工作台（账号、登录、对话分配，见 [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md)），作为第三个接手通道按 §8.2 接口接入（切换到「关联 CRM」后剩两个接手通道，见 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md)）；经 `ai_billing_hub` 调用模型（§10）。（2026-12-24 标注：工作台与对话分配的代码已做完；计费还没接通；三种接手的真机验收、例 1、3、5、6 的浏览器走查与类别判断的人工抽查也还没做。） | [DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 批准（已满足，2026-12-07）；billing 侧标准接口上线，建项目、录价格、发 AI 密钥 | 三种接手各自验收（CRM 收件箱一种在切换后改为关联 CRM 的验收）；对话分配需求第 5 节的例 1～11 通过（REQUIREMENTS_ASSIGNMENT.md）；billing 里能看到 Chatbot 各项目用量 |
| **3 业务系统接入、多租户开户、自托管** | 每个租户用自己的项目 AI 密钥、余额用完时停用（§10）；CRM、ERP 按契约提供能力，Demo 零售机器人切过去并删旧客户端；CRM 关联（[DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md)）迁到契约；客户号码经 Embedded Signup 开户；托管专属与自托管打包。Stock Core 等它深度融合（C-21）后期再接，只作为按契约开放能力的业务系统，不新增平台聊天渠道（Q-24） | 各系统侧任务；接第一个付费客户之前，`ai_billing_hub` 要先做到部署时 AI 不中断、语音转写经它上线并在 Demo 验收（§10） | 至少一个外部客户租户上线 |
| **4 客户自助后台** | 客户自己改知识、开关能力、管理工作台账号 | 自助范围另行设计、批准（B-02、G-02） | — |

1a 与 1b 都依赖阶段 0，彼此不依赖（R-6.1）：1a 只用 WhatsApp 渠道与回音接管；1b 只用 Demo 实例。Acuven 官网的网页聊天窗口（匿名、只答知识）在 1b 做出聊天窗口后可以随时加，不算 1a 的出口。详细设计见 [DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md)（Kelvin 2026-12-26 批准）。

## 13. 阶段 0 任务拆分草案

按模板「一任务一层（数据库 / 业务规则 / 接口 / 前端）、允许路径是精确文件清单、超过 12 个路径先拆、每个任务合并后都能单独通过检查与 CI」的粒度；部署与平台文件单列「部署」「平台」。**只是草案，不写进 `.platform/`**；登记时编号为 `CHAT-TASK-NNN`（Q-01，OpenClaw `project_id` 为 `chatbot`），下表简写为 `CHAT-0xx`，登记时按当时代码重新核对路径（尤其是 013、015、016 的调用方清单与测试文件）。

- **实现方**：「会话」= 在本仓库的会话里实现、开 PR；「Worker」= 登记后可交 OpenClaw。001～004 在 OpenClaw 登记之前，只能由会话做；改部署工作流、部署脚本的任务也由会话做；`.platform/` 路径控制面一律拒收（`acuven-openclaw-control-plane/worker/paths.py`）。
- 路径名避开控制面的敏感词规则（文件名里不能含 `secret`、`key`、`token` 等词，不能是 `.env*`）。
- 🔍 = 改状态机或真实数据，按本仓库 `tasks/REVIEW.md` 走冷审。新建文件的路径是建议。
- 有两处为了「每个任务单独 CI 绿」保留了一个任务寿命的过渡封装（012→029、014→015），在后一个任务里删除，验收写明「过渡封装已删」。

| 编号 | 层 | 实现方 | 内容 | 允许改的路径 | 验收要点 | 依赖 |
| --- | --- | --- | --- | --- | --- | --- |
| CHAT-001 | 部署 | 会话 | 健康检查报出提交 SHA（构建时注入） | `backend/app/main.py`、`backend/Dockerfile`、`backend/tests/test_health.py` | `/health` 返回 `commit`；未注入时的值有测试 | — |
| CHAT-002 | 部署 | 会话 | 新增 CI：`unit`（后端 pytest，Python 版本与镜像一致）、`frontend`（构建） | `.github/workflows/ci.yml` | PR 上两个 job 绿；job 名与 `required_status_checks` 一致 | — |
| CHAT-003 | 部署 | 会话 | 部署工作流达到 D1–D5：部署 `DEPLOY_SHA`、上线后健康检查核对 SHA、`cancel-in-progress: false`、`timeout-minutes` ≤ 25；保留主机部署锁 | `.github/workflows/deploy.yml`、`deploy/healthcheck.sh`、`docker-compose.prod.yml` | 真实部署后健康检查报出该 SHA；容器起不来时工作流红 | 001 |
| CHAT-004 | 平台 | 会话 | `.platform/` 三文件（`tasks.yaml` 默认 deny）、planning-v1 计划块放新建的 `docs/TODO.md`，`tasks/todo.md` 冻结为历史（Q-25）、`CLAUDE.md`/`AGENTS.md` 补模板规则块（保留本仓库已有约定） | `.platform/project.yaml`、`.platform/commands.yaml`、`.platform/tasks.yaml`、`docs/TODO.md`、`CLAUDE.md`、`AGENTS.md` | `contract_check` / `onboard check` 为 ready | 002、003；Q-01、Q-21、Q-25 |
| CHAT-005 | 业务规则 | Worker | 实例开关 `CHATBOT_ENV`：`production` 下不挂 §4「仅 Demo」的路由与任务，相关配置被设置时拒启动；未设置拒启动 | `backend/app/config.py`、`backend/app/instance.py`、`backend/app/main.py`、`backend/tests/test_instance.py` | 两种取值下的路由表测试；未设置拒启动。**合并前** Demo 的 `backend/.env` 已加 `CHATBOT_ENV=demo`（§14） | 003 |
| CHAT-006 | 数据库 | Worker | 引入 SQLAlchemy 与 Alembic：基线迁移接管现有三张审计表（不存在则按现有结构建，已存在不动）；按 [SCHEMA_PHASE0.md](SCHEMA_PHASE0.md)（2026-12-06 批准）建 `chatbot_instance` 与阶段 0 的租户各表；迁移前核对实例记录（启动核对挪到 007） | `backend/requirements.txt`、`backend/alembic.ini`、`backend/migrations/env.py`、`backend/migrations/versions/0001_baseline.py`、`backend/migrations/versions/0002_tenancy.py`、`backend/app/tenancy/__init__.py`、`backend/app/tenancy/models.py`、`backend/app/tenancy/db.py`、`backend/tests/test_migrations.py`、`backend/tests/test_tenancy_db.py` | SCHEMA_PHASE0 §4.2 例 1～7 在真实 MySQL 上通过；模型与迁移一致 | 005；Q-15 |
| CHAT-007 | 部署 | 会话 | 镜像带上 `alembic.ini` 与 `migrations/`；部署时先跑 `alembic upgrade head`，失败则不切容器、工作流红；应用启动时核对实例记录（从 006 挪来：006 合并即部署，而那时部署还不跑迁移） | `.github/workflows/deploy.yml`、`deploy/migrate.sh`、`backend/Dockerfile`、`backend/app/main.py`、`backend/tests/test_instance.py` | 真实部署跑通迁移；故意失败时旧容器保持运行；库里没有或不一致的实例记录拒启动 | 006 |
| CHAT-008 | 数据库 | Worker | 凭据加密存放与主密钥轮换 | `backend/app/tenancy/vault.py`、`backend/app/config.py`、`backend/tests/test_tenancy_vault.py` | 库里无明文；换主密钥后可读 | 006 |
| CHAT-009 | 业务规则 | Worker | 租户配置服务层：建租户、加 App、加渠道、导入机器人、设白名单/管理号码/接手方式/核验方式，每项写 `audit_log` | `backend/app/tenancy/service.py`、`backend/tests/test_tenancy_service.py` | 各操作与审计记录测试。**登记时拆成两个任务**（预审估计超过 1500 行）：CHAT-TASK-009 做公共部分与租户、Meta App、重新加密凭据，CHAT-TASK-027 做机器人与渠道；下面依赖 009 的任务登记时依赖 027 | 008 |
| CHAT-010 | 接口 | Worker | 运营命令（容器内 CLI），只调用 009 的服务层 | `backend/app/tenancy/cli.py`、`backend/tests/test_tenancy_cli.py` | 命令全流程测试 | 009 |
| CHAT-011 | 业务规则 | Worker | Demo 租户迁移：从 `bots/data/*.json` 与现有 `WHATSAPP_*` 生成 Demo 租户、App、渠道；机器人与工具注册改为按租户从库读 | `backend/app/tenancy/seed_demo.py`、`backend/app/bots/registry.py`、`backend/app/tools/registry.py`、`backend/tests/test_seed_demo.py`、`backend/tests/test_registry.py` | 迁移幂等；生成的机器人与现有 JSON 逐字段一致；工具名校验仍在启动时报错。**登记时拆成两个任务**：CHAT-TASK-011 是生成 Demo 租户的运营命令（库里先有数据），CHAT-TASK-028 是机器人与工具改为从库读（要读的数据已在线上生成之后才合并） | 009 |
| CHAT-012 🔍 | 业务规则 | Worker | 渠道解析；发送与取媒体按渠道凭据（旧签名留一个过渡封装指向 Demo 渠道） | `backend/app/tenancy/resolve.py`、`backend/app/services/whatsapp.py`、`backend/app/services/whatsapp_media.py`、`backend/tests/test_whatsapp_routing.py`、`backend/tests/test_whatsapp.py`、`backend/tests/test_whatsapp_media.py` | 两个渠道各用自己的凭据发送；现有测试全绿 | 011 |
| CHAT-013 🔍 | 接口 | Worker | Webhook 按 `phone_number_id` 找渠道、按其 App 验签；所有发送调用方传渠道；删过渡封装。登记时拆成 CHAT-013（入站；一轮对话里的渠道放在「本轮渠道」上下文里，不逐个函数传参）与 CHAT-029（CRM 与导演台从接手方式为 CRM 收件箱的渠道发送，判据同 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) 6.4；删过渡封装） | `backend/app/routers/whatsapp_webhook.py`、`backend/app/services/crm_send.py`、`backend/app/services/notify.py`、`backend/app/services/outbox.py`、`backend/app/services/transcribe.py`、`backend/app/tools/erp.py`、`backend/app/tools/realestate.py`、`backend/tests/test_end_to_end.py`、`backend/tests/test_crm_send.py`、`backend/tests/test_notify.py` | 未知号码不处理；两渠道各自验签；过渡封装已删；现有测试全绿 | 012 |
| CHAT-014 🔍 | 数据库 | Worker | Redis 键加渠道维度（过渡封装指向 Demo 渠道）；去重与每日限额从进程内存移到 Redis；现有 `chat:user:*` 一次性迁移脚本。登记时渠道取 CHAT-013 的「本轮渠道」，调用方不改签名；`doc_store` 并入本任务 | `backend/app/services/user_store.py`、`backend/app/session_store.py`、`backend/app/tasks/migrate_redis_layout.py`、`backend/tests/test_user_store.py`、`backend/tests/test_session_store.py`、`backend/tests/test_migrate_redis_layout.py` | 两渠道同号码互不可见（R-2.3）；迁移幂等；多进程去重测试 | 013 |
| CHAT-015 | 接口 | Worker | 路由与导演台一侧的存储调用方改传渠道。登记时改为这些入口进入行业演示渠道，并删过渡封装（原 016 的一半） | `backend/app/routers/chat.py`、`backend/app/routers/console.py`、`backend/app/routers/whatsapp_webhook.py`、`backend/app/console/autoplay.py`、`backend/app/tasks/seed_console.py`、`backend/tests/test_chat_api.py`、`backend/tests/test_autoplay.py`、`backend/tests/test_seed_console.py` | 现有测试全绿 | 014 |
| CHAT-016 🔍 | 业务规则 | Worker | 服务一侧的存储调用方改传渠道；删过渡封装。**登记时取消**：渠道走上下文后服务一侧不用改，`doc_store` 并入 014、删过渡封装并入 015；依赖 016 的任务改依赖 015 | `backend/app/services/audit.py`、`backend/app/services/crm_events.py`、`backend/app/services/crm_send.py`、`backend/app/services/handover.py`、`backend/app/services/llm.py`、`backend/app/services/notify.py`、`backend/app/services/doc_store.py`、`backend/app/tools/local.py`、`backend/tests/test_handover.py`、`backend/tests/test_crm_events.py` | 过渡封装已删；现有测试全绿 | 015 |
| CHAT-017 | 数据库 | Worker | 审计表加 `tenant_id`、`channel_id`、`customer_ref`，历史行归到 Demo 租户；`audit.py` 去掉运行时建表、写新列 | `backend/migrations/versions/0003_audit_tenant.py`、`backend/app/services/audit.py`、`backend/tests/test_audit.py` | 历史行归属正确；按租户查询测试 | 011、016 |
| CHAT-018 | 业务规则 | Worker | 搬 aichat：白名单与管理指令（`#list`/`#hold`/`#bot`），按渠道配置。**登记时调整**：CHAT-TASK-018 只做白名单，连同接进回调；管理指令移到 019 | `backend/app/channels/allowlist.py`、`backend/app/channels/admin_commands.py`、`backend/tests/test_allowlist.py`、`backend/tests/test_admin_commands.py` | aichat 对应用例迁过来全绿 | 016 |
| CHAT-019 | 接口 | Worker | Webhook 接上白名单与管理指令（管理指令先于白名单；白名单外不写历史、不改状态）。**登记时调整**：白名单部分已并入 018；本任务做管理指令（规则与接进回调），排在 020 之后，因为 `#hold` 的 30 天要存在统一状态机的表里 | `backend/app/routers/whatsapp_webhook.py`、`backend/tests/test_webhook_allowlist.py` | 白名单为空时不回任何人（R-6.2） | 018 |
| CHAT-020 🔍 | 业务规则 | Worker | 统一接手状态机（§8.1）与通道接口（§8.2）；状态存在 `customer_conversation` 表（[DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 5.8 节上半）：加一版建表的迁移与模型，把 Redis 里现有的接手标记搬进去（按现有两个时间戳算出 `state`、`since`、`expires_at`，已过期的不搬）；`expires_at` 在开始一轮时就写，后台循环主动结束到期的一轮；手机 App 回音通道（aichat 的 `auto`/`hold`、`#bot`、自回音防护）；CRM 收件箱通道（包住现有 J-04 代码）。登记时拆成数据库、规则两个任务，迁移与模型的路径届时补 | `backend/app/services/handover.py`、`backend/app/channels/handover_channels.py`、`backend/app/channels/echo.py`、`backend/app/channels/crm_inbox.py`、`backend/tests/test_handover.py`、`backend/tests/test_echo_handover.py` | 现有接手测试全绿；回音、hold、各种退出方式测试；状态存在这张表、读不到时不回答、要人工 24 小时没人接回到 AI | 016、017（迁移排在它之后）；Q-27 |
| CHAT-021 🔍 | 接口 | Worker | Webhook 回音、CRM 接口、导演台接到统一状态机；回调里七处「有人接手就不出声」的判断收成一个函数（[DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 7.4 节） | `backend/app/routers/whatsapp_webhook.py`、`backend/app/routers/internal_crm.py`、`backend/app/routers/console.py`、`backend/tests/test_internal_crm.py`、`backend/tests/test_crm_handback.py`、`backend/tests/test_console_routing.py` | 现有测试全绿；推给 CRM 的 `handover_changed` 不变 | 020、019 |
| CHAT-022 | 业务规则 | Worker | 搬 aichat：coexistence 同步字段处理与原始数据落盘，按保留期清理。登记时依赖改为 018（不依赖 015） | `backend/app/channels/coexistence.py`、`backend/app/tasks/cleanup_coexistence.py`、`backend/tests/test_coexistence.py` | 写失败返回让 Meta 重投；清理按保留期 | 016；Q-16 |
| CHAT-023 | 接口 | Worker | Webhook 接上 coexistence（同步字段先于号码过滤与白名单处理）；登记 024 时加上触发同步的运营命令 `channel sync` | `backend/app/routers/whatsapp_webhook.py`、`backend/app/tenancy/cli.py`、`backend/app/tenancy/service.py`、`backend/tests/test_webhook_coexistence.py` 与两者的测试 | 白名单外号码的同步数据照样落盘 | 022、021、024、030 |
| CHAT-024 | 业务规则 | Worker | 搬 aichat 接入脚本：`exchange`/`sync`/`check` 改为服务层操作与运营命令，结果写渠道记录。**登记时拆成两个任务**：CHAT-TASK-024 只做 Graph 请求，CHAT-TASK-030 做服务层与命令；订阅从 `exchange` 拆出来可单独重试，`sync` 命令随 023 交付（回调接上之前触发会丢数据） | `backend/app/tenancy/whatsapp_onboard.py`、`backend/app/tenancy/cli.py`、`backend/tests/test_whatsapp_onboard.py` | 用模拟 Graph 响应跑通三步 | 010 |
| CHAT-025 | 部署 | 会话 | 生产实例：compose 服务、环境模板、部署工作流按同一 SHA 部署第二个实例；阶段 0 无公网入口，健康检查在容器网络内（域名在 1a 切） | `docker-compose.production.yml`、`deploy/production.env.example`、`.github/workflows/deploy.yml`、`deploy/healthcheck.sh` | 生产实例健康检查报 SHA；无渠道、白名单为空时不回复 | 007、017、019、023；Q-12～Q-14 |
| CHAT-026 | 文档 | 会话 | 新建仓库根 `README.md`；`docs/data-flow-pdpa.md` 按合并后更新；本组文档标注已实施部分 | `README.md`、`docs/data-flow-pdpa.md`、`docs/product/DESIGN.md` | 只跑文档相关检查 | 025 |

阶段 0 最后一项照本仓库约定是真机验收（Kelvin）：Demo 实例抽演一段行业对话与一次 CRM 接手，确认行为不变。

## 14. 仓库外的事项（不在本仓库任务里）

| 事项 | 谁 | 时点 |
| --- | --- | --- |
| GitHub 仓库改名、GHCR 镜像名（VPS `/opt/ai_chatbot/.env` 的镜像变量同步改）、分支保护与必需检查 | Kelvin | 阶段 0 开始时（Q-01、Q-13、Q-21） |
| Demo 的 `/opt/ai_chatbot/backend/.env` 加 `CHATBOT_ENV=demo` | Kelvin | CHAT-005 合并前 |
| OpenClaw 控制面登记（`worker: none`、`status: pilot`，再分配 Worker） | 控制面会话 | CHAT-004 合并、`onboard check` ready 后 |
| 生产实例的 MySQL 库与账号、部署目录、`backend/.env`、仓库变量 `PRODUCTION_DEPLOY_PATH`（步骤见 `deploy/production.env.example`） | Kelvin | CHAT-025 的 PR 合并之后；设变量之前工作流跳过生产部署 |
| 停 aichat 容器，`aicustomer.acuventech.com` 的 nginx vhost 改指生产实例 | Kelvin / 会话 | 1a |
| `acuven_aichat` 归档、README 指向新仓库 | Kelvin / aichat 会话 | 1a 跑稳后 |
| `acuven-shop` 需求文档按契约修订、重新批准，再登记网店侧任务（清单、调用接口、令牌、嵌入、核验） | 网店会话、Kelvin | 1b |
| `ai_billing_hub` 在内部租户下建项目、录价格、发 AI 密钥（签名凭据不交给 Chatbot） | Kelvin（ADMIN） | 阶段 2，它的标准接口上线之后 |
| `acuven_hub/DECISIONS.md` E-21 状态、`E:\projects\CLAUDE.md` 项目表 | 对应会话 | 本文档批准后、改名后 |

## 15. 风险

- **生产实例是 Acuven App 号码的唯一入口**：它停机 = 经该 App 接入的所有租户的 WhatsApp 停。缓解：按 SHA 部署、健康检查门禁、出问题回滚；Meta 会重投失败的 webhook 一段时间。
- **Demo 行为回归**：阶段 0 动了入站路由、状态键、接手状态机三处核心。缓解：这几项标 🔍、现有 49 个测试文件全绿是硬门槛、最后真机抽演。
- **Meta 手续时间不可控**：1a 可能久等。缓解：1a 与 1b 并行（R-6.1）；生产实例先空跑。
- **契约过早定死**：v1 只有网店一个实现方。缓解：契约带版本号（契约 §9），v1 只承诺网店样板用到的部分，CRM、ERP 接入时可以升 v1.x。
- **阶段 0 任务多**（26 个）：大多是机械的「加渠道维度」。缓解：按依赖串行，每个任务合并后单独 CI 绿；🔍 只标状态与路由几项。

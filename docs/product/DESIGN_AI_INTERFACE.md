# 经 ai_billing_hub 的标准接口调用 AI：Chatbot 一侧的实现

> 版本：0.1｜2026-12-27｜状态：**已批准**（Kelvin 2026-12-27，K-1～K-4 都按推荐）
>
> 上位设计是 `ai_billing_hub` 的 `docs/design/AI-STANDARD-INTERFACE.md`（v7，已批准，下称「标准接口设计」）。它定了接口长什么样、Chatbot 要改哪几件事（第 2.8 节）。本文件只写 Chatbot 这边怎么做，并把实现与测试要用到的契约抄在附录里：做任务的 Worker 看不到那个仓库。两边不一致时以标准接口设计为准，停下说明。
>
> 碰计费，属设计闸门（`CLAUDE.md`）：设计一变，改动部分的批准作废。
>
> 「现状」指 2026-12-27 的 `master`（`abe51d9`）。

---

## 1. 要做成什么

- 打开开关后，回复顾客、网页聊天、判断类别三处调用都经标准接口，环境里没有 Anthropic 密钥。
- 开关默认关。关着时行为与现在完全一样，包括失败时的话术：不转人工、不计数。
- 不自动改回直连：接口停，AI 就停。

不做：语音转写（另有设计）；按租户存密钥（阶段 3）；删掉用量上报的代码（切换稳定后）；导演台与本地用量记录不变；`backend/scripts/` 下两个手工探针照旧用自己的 Anthropic 密钥。

## 2. Kelvin 定的（都按推荐）

| 编号 | 问题 | 推荐 |
| --- | --- | --- |
| K-1 | AI 停用或连续失败、已转给同事时，对顾客说什么 | 见 4.3 的三种语言。不说「没有办成」，因为中途可能已经订好了；不说「可以继续问我」。分配的渠道上，它也替换现有的「已转给同事」「在排队」几句，代价是顾客不会被告知同事现在不在线 |
| K-2 | 开关打开但配置不对时 | **程序拒绝启动**，写明是哪个变量。只记日志的话，写错开关会悄悄改回直连、绕过计费。部署前的核对先查同样几项，所以部署不会因此停掉正在跑的；手工改环境再重建容器时，写错了 Demo 会停到改对为止 |
| K-3 | 「连续两次失败」记在哪 | 记在顾客档案上，跟着这一段对话走；成功一次就清掉，发 `menu` 换一段也重新数 |
| K-4 | 工具已经办成了事（比如下了单），接着第一次普通失败，怎么说 | **照旧回「请稍后再试」，先接受**。顾客重试时模型不知道已经办过，可能重复下单；现在就是这样，走接口后中途失败会多一些。生产实例目前只有转人工一个工具，碰到的只有 Demo 的假订单。生产接业务工具之前要重新处理（网页窗口已由 [DESIGN_INTEGRATION.md](DESIGN_INTEGRATION.md) 第 7 节解决：写入在顾客按按钮那一步；WhatsApp 接业务工具之前仍要处理）。另一种做法是这一轮用过工具的第一次就转人工，代价是只查了一下资料也会转 |

## 3. 设置与核对

### 3.1 设置

都是文字，默认空。

| 变量 | 内容 |
| --- | --- |
| `AI_HUB_ENABLED` | 去掉首尾空格后，`true` 是开，空或 `false` 是关，别的是写错 |
| `AI_HUB_BASE_URL` | 标准接口的地址，到 `/anthropic` 为止，SDK 自己接后面的路径 |
| `AI_HUB_CLIENT_ID` | 项目的客户端编号 |
| `AI_HUB_API_KEY` | 项目的 AI 密钥 |
| `AI_HUB_TENANT_SLUG` | 只有生产实例用：这把密钥属于哪个租户 |

### 3.2 启动前的核对

关着直接过。开着时，下面任何一条不满足都不过：

1. 地址是 https，或者是 http 而主机名里没有点（同一台机器上 docker 网络里的服务名）；路径正好是 `/anthropic`，末尾多一个斜杠也算；没有账号、查询参数与片段。
2. 客户端编号与密钥都有，只有可见的 ASCII 字符（没有空白；带中文或弯引号的，SDK 发请求时会直接抛错）。
3. 没有 `ANTHROPIC_API_KEY`；进程的环境变量里也没有 `ANTHROPIC_AUTH_TOKEN`：0.125.0 实测不会把它发出去，但环境里本来就不该有 Anthropic 的凭据。
4. 用量上报是关的（`BILLING_REPORT_ENABLED` 为空或 `false`；写错的也不过）。两个都开，同一次调用会记两遍账，去重挡不住。
5. 不是 Demo 时：没有 `OPENAI_API_KEY`；设了租户，而且库里有这个租户，逐字比。

开关写错，关着开着都不过。说明里只写变量名与原因，不写值。

核对在两个地方跑：部署切换前（`app/switch_check.py`）与程序启动时（`app/main.py`），见 K-2。另外，开关不是关的时候，用量上报模块自己也不启动。

## 4. 调用与失败

### 4.1 客户端

一个工厂建三处客户端（`backend/app/services/ai_client.py`）。密钥用 SDK 的 `api_key` 参数传，不用 `auth_token`：接口只认 `X-Api-Key`。

| 用处 | 开着时的时限 | 重试 |
| --- | --- | --- |
| WhatsApp 与运营者网页的回复 | 读 100 秒、连接 5 秒 | SDK 默认（2 次） |
| 网页聊天 | 照旧：读 40 秒、连接 5 秒 | 照旧：0 |
| 判断类别 | 照旧：10 秒 | 照旧：0 |

**100 秒与 0 次不能随手改**：读超时短于 100 秒又开着重试，SDK 会把接口还在做的那次再发一遍，一次调用收几次费。关着时，回复客户端仍是 SDK 默认的时限，不变。

每次调用带 `X-Acuven-Client-Id`、`X-Acuven-Feature`，有对话编号时带 `X-Acuven-Conversation-Id`。`feature` 是：Demo 用 `industry_demo`，生产用 `customer_service`，加点，再加 `reply` 或 `classify`。

生产实例上，这一轮的渠道不属于 `AI_HUB_TENANT_SLUG` 那个租户的，**不调模型**，当作一次失败；不许用这把密钥。

SDK 锁定在 0.125.0：接口拒绝没见过的字段，升级要先过第 6 节的测试。

### 4.2 什么算失败

- 算：SDK 抛的 `APIError`（重试之后仍不成的），以及上面「没有密钥可用」。
- 不算：接口正常应答，但拒答、写到上限、没有文字，或者工具循环结束时没有应答可用。这些照旧回现有的致歉话术，并且清掉计数。
- **停用**：错误正文里 `error.code` 是 `AI_SERVICE_BLOCKED`。只认这个代号，不认 403。

### 4.3 WhatsApp

| 情况 | 做什么 |
| --- | --- |
| 第一次失败 | 现有的致歉话术，记下「这段对话上一次失败了」 |
| 同一段对话接着又失败 | 转人工 |
| 停用 | 第一次就转人工，也算一次失败 |
| 成功一次 | 清掉记号 |
| 这一轮模型已经叫了人工，之后调用失败 | 当作已转人工，说下面那句 |

**先看还是不是机器人的对话**（不分配的渠道）：模型在想的时候，同事可能已经接手，顾客也可能发了 `menu`。转人工之前重读档案，已经有人接手、或者换了机器人或对话编号的，不转、不说那句，由现有的复查把这一轮丢掉。档案上还没有对话编号的算同一段；这一轮模型自己叫过人工的不受此限。分配的渠道，现有的两步已经挡住了这两种情况。

转人工走 `request_human_help` 工具现在的那套动作，两种渠道（分配、不分配）与同事的提醒都不用另写。转不成（没有接手的渠道、库连不上）时回致歉话术，不说已转。

转成之后说：

| 语言 | 话术 |
| --- | --- |
| 中文 | 抱歉，我暂时没法继续处理。已为您转给同事，同事会在这里跟进确认。 |
| 英文 | Sorry, I can't continue on my end right now. I've passed this to a colleague, who will follow up with you here. |
| 马来文 | Maaf, saya tidak dapat teruskan buat masa ini. Saya telah serahkan kepada rakan sekerja saya, yang akan membuat susulan dengan anda di sini. |

分配的渠道上，现有的两句「在排队」写着「这期间您可以继续问我」，AI 停着时不对；「好的，已为您转给同事」又像是顾客自己要求的。所以记号还在时，这几句一律换成上面那句，包括后台补发的。类别菜单照发；判断类别用的也是 AI，停用时一律判断不了，顾客会先看到菜单。

排队期间顾客再写来，照旧先问模型：接口恢复了就正常回答并清掉记号；没恢复就再说一遍那句。被停用的调用接口直接拒绝，不花钱。

有意接受的几处：

- 同事把对话交还之后，记号还在：中间没有成功过，下一次失败就直接转人工。
- 几条消息同时在处理时，计数可能差一次：同时失败的都算第一次；与失败同时进行的那次成功，不一定清得掉记号。
- 顾客直接说「找人工」时没有调过回复模型，也就没有记号，进了排队仍可能听到「可以继续问我」；下一句失败时纠正。

### 4.4 网页聊天

第一版没有接手。第一次失败回致歉话术；接着又失败、或停用时，回现有的「到 WhatsApp 找我们的同事」那句，并带上「找真人」的标记（窗口据此显示按钮）。记号同样记在访客档案上。

### 4.5 运营者的网页聊天

与 WhatsApp 用同一个函数，跟着变，不另外处理。

## 5. 顺序

| 任务 | 内容 |
| --- | --- |
| CHAT-TASK-175 | 设置、客户端工厂、核对与互斥、锁定 SDK。还没有地方用这个工厂 |
| CHAT-TASK-176 | 三处调用改用工厂，真的 SDK 对着模拟接口跑 |
| CHAT-TASK-177 | WhatsApp：停用与连续失败转人工 |
| CHAT-TASK-178 | 网页聊天：同上，改给 WhatsApp 链接 |

都不用等 `ai_billing_hub` 上线：开关关着，测试对着模拟接口跑。**打开开关**要等它的 AIH-TASK-285 上线、这四条都合并，并由 Kelvin 在计费后台建好项目、录好价格。

退回去：开关改成 `false`，把 `ANTHROPIC_API_KEY` 放回去，重建容器。

## 6. 测试

- 真的 SDK，网络用替身：带图片、PDF、引用、`thinking` 块的工具循环跑两轮，逐个请求对照附录 A。
- 附录 B 的每一种错误：调了几次、顾客看到什么。
- 关着时现有测试一条不改、全部通过。

登记前做过原型（没有提交）：五个行业机器人的请求，直接用 `ai_billing_hub` 已合并的校验代码（AIH-TASK-277）查过，全部通过；附录 B 的重试次数是用 0.125.0 实测的；第 4 节的主要情况都跑过，包括同事中途接手与中途发 `menu`。没有对着真的接口跑过，它还没上线。

## 附录 A. 接口接受的请求

- 地址的查询参数只许没有，或者只有一个 `beta=true`（工具循环会带）。
- 密钥放在 `X-Api-Key`，客户端编号放在 `X-Acuven-Client-Id`，都必须有；没有 `Authorization`。
- `anthropic-version` 只许 `2023-06-01`；`anthropic-beta` 没有，或只有 `structured-outputs-2025-12-15`。
- `X-Acuven-Feature` 是小写字母开头的段用点连起来，2 到 4 段，总长 64 以内；`X-Acuven-Conversation-Id` 是 1 到 128 个字母、数字、点、下划线、冒号、连字符。
- 请求体的顶层字段只许：`model`、`max_tokens`、`system`、`messages`、`tools`、`tool_choice`、`thinking`、`output_config`、`stop_sequences`、`stream`（只能是 `false`）。
- 内容块只许：`text`、`image`、`document`、`tool_use`、`tool_result`、`thinking`、`redacted_thinking`；图片与文件的来源只许 `base64`。
- `tools` 没有 `type` 或为 `custom`；`cache_control` 只许 `ephemeral`，有 `ttl` 时只许 `5m`；`output_config` 只许 `effort`、`format`。
- `max_tokens` 至多 8192，`messages` 至多 200 条，请求体至多 30 MB。

## 附录 B. 接口给的错误

正文：`{"type": "error", "error": {"type": "…", "code": "…", "message": "…"}, "request_id": "…"}`。除标「无」的两种，都带响应头 `x-should-retry`。

| 状态 | `code` | `x-should-retry` | 默认重试的客户端一共发几次 |
| --- | --- | --- | --- |
| 401 | `AI_AUTH_FAILED` | false | 1 |
| 403 | `AI_SERVICE_BLOCKED` | false | 1 |
| 400 | `MODEL_NOT_ALLOWED`、`VALIDATION_ERROR`、`PROVIDER_REJECTED_REQUEST` | false | 1 |
| 411 | `LENGTH_REQUIRED` | false | 1 |
| 413 | `PAYLOAD_TOO_LARGE` | false | 1 |
| 424 | `AI_GATEWAY_UNAVAILABLE` | 无 | 1 |
| 429 | `RATE_LIMITED` | 无 | 3 |
| 429 | `AI_PROVIDER_RATE_LIMITED` | true | 3 |
| 502 | `AI_PROVIDER_UNAVAILABLE` | true | 3 |
| 502 | `AI_PROVIDER_RESULT_UNKNOWN` | false | 1 |
| 503 | `AI_BUSY`、`AI_STORE_UNAVAILABLE` | true | 3 |
| 503 | `AI_PROVIDER_NOT_CONFIGURED`、`AI_USAGE_NOT_PERSISTED` | false | 1 |
| 504 | `AI_PROVIDER_TIMEOUT` | false | 1 |

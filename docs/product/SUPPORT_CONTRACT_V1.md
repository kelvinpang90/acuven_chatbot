# 客服接入契约 v1

> 版本：0.9（契约 `1.5`）｜2027-01-01｜状态：**0.9 加 WhatsApp 按来信号码认人，与在 WhatsApp 上回复「确认」**（6.2、6.3、5.2、5.3），随 [DESIGN_WHATSAPP_IDENTITY.md](DESIGN_WHATSAPP_IDENTITY.md)，Kelvin 2026-12-31 批准做法；Chatbot 这一侧还没有实现。**0.8 加客户登记、报价要求、报修三个包，与请求里的联系方式**（12.9、4.0、4.1），随 [DESIGN_CONTACT_FORM.md](DESIGN_CONTACT_FORM.md)，Kelvin 同日批准做法；Chatbot 这一侧还没有实现。**0.7 加运费包与下单链接包**（12.7、12.8，付款回调 7.3），随 [DESIGN_MORE_PACKS.md](DESIGN_MORE_PACKS.md) 第一批，Kelvin 同日批准做法；其余的包各自开工前再加。Chatbot 这一侧还没有实现。**0.6 在 12.5 加 `restricted` 与 `bookable`**（随 [DESIGN_INDUSTRIES.md](DESIGN_INDUSTRIES.md) 1.0，Kelvin 同日批准做法；没有系统实现过 1.2，所以不升契约版本）；**0.5 为 Kelvin 2026-12-30 批准**（随 [DESIGN_CAPABILITY_PACKS.md](DESIGN_CAPABILITY_PACKS.md)：新增第 12 节能力包；不是本人的订单改答 `NOT_FOUND`；接入要先过验收。Chatbot 仍收 `1.1` 的清单。**Chatbot 这一侧还没有实现 1.2**：做好之前发出的版本仍是 `1.1`，不判断包、不检查答案格式，也还没有验收命令；进度看 `docs/TODO.md`）；0.4 为 Kelvin 2026-12-27 批准（随 [DESIGN_INTEGRATION.md](DESIGN_INTEGRATION.md) 第 10 节：新增预览接口、写入一律先由顾客按确认、补上限；没有系统实现过 `1.0`，所以 Chatbot 只认 `1.1` 起的 `1.x`）；0.3 为 Kelvin 2026-12-10 批准（只改 §10 末段，随 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md)）；0.2 为 Kelvin 2026-11-26 批准，相关待决定问题同日全部按推荐答复。
>
> 这是业务系统（网店、CRM、ERP、Stock Core 及以后的项目）把能力开放给顾客侧 AI Chatbot 的约定。E-21 建议「客服侧不为单个系统写专门代码」，本契约就是那条唯一的接法。需求见 [REQUIREMENTS.md](REQUIREMENTS.md) R-3、R-5，设计见 [DESIGN.md](DESIGN.md) §7，待决定问题与答复见 [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md)。
>
> v1 只承诺阶段 1b 网店样板用到的部分；CRM、ERP 接入（阶段 3）需要的新东西以 `1.x` 增量加入（§9）。

---

## 1. 角色

| 角色 | 是谁 | 在本契约里做什么 |
| --- | --- | --- |
| Chatbot | 合并后的顾客侧 AI Chatbot 的一个实例（Demo 或生产） | 拉能力清单、按规则调用能力、接收回调、渲染网页聊天窗口 |
| 业务系统 | 接入的系统的一个部署（如网店 Demo） | 提供能力清单与调用接口、签发网页身份令牌、提供渠道核验、在自己后台让有权人员确认高风险写入、回调 Chatbot |
| 租户 | 在 Chatbot 里用这个业务系统服务自己顾客的一方 | 打开或关闭每项能力、收紧风险级别（R-3.2） |

一次「接入」= Chatbot 实例里的一条 integration 记录（DESIGN §5.1）：一个租户 × 一个业务系统部署，带业务系统地址、两个方向的签名密钥、业务系统给这个租户的标识 `tenant_ref`。

**密钥由谁签发**：接入时由 Acuven 人员用 Chatbot 的运营命令生成两把密钥（Chatbot → 业务系统、业务系统 → Chatbot），Chatbot 一侧加密存库；业务系统一侧由同一位运营者经安全渠道放进业务系统的环境配置（不进任何仓库、不经聊天或邮件明文）。轮换同样由运营命令发起，新旧并存期间两把都认。

## 2. 服务间签名

两个方向（Chatbot → 业务系统；业务系统 → Chatbot 的回调）都签名，**每个方向一把独立密钥**，每把支持新旧两把并存以便轮换（J-04 已是这个做法）。

采用 `ai_billing_hub` 的集成请求签名格式（见该仓库 `docs/api.md`「集成请求签名」，Q-08）：

- 请求头：`X-Acuven-Api-Key`（密钥标识，不是密钥本身）、`X-Acuven-Key-Version`、`X-Acuven-Timestamp`（Unix 秒）、`X-Acuven-Request-Id`（每次 HTTP 尝试都换新）、`X-Acuven-Signature`。
- 签名：HMAC-SHA256，小写十六进制；被签内容是 `ai_billing_hub` 定义的五行规范串（方法、规范化的路径与查询串、时间戳、Request-Id、原始请求体的 SHA-256）。具体规范化规则以该文档为准，本契约不另写一份。
- 时间偏差超过 300 秒拒绝；同一密钥下 Request-Id 在窗口内重复则拒绝（防重放）。
- 鉴权失败一律 `401`，不说明是哪一项失败。

选它而不是本仓库 J-04 现用的「时间戳 + 正文」两头格式的理由：本契约有多个路径，J-04 的签名不覆盖方法与路径，抓到的一个请求体在 5 分钟内可以被投到另一个路径；`ai_billing_hub` 的格式覆盖了这两样，还有 Python 接入包可以复用。J-04 现有的 CRM 接口在阶段 3 迁移前保持原样（§10）。

## 3. 能力清单

`GET {base_url}/acuven-support/v1/manifest`（签名，Chatbot → 业务系统）。Chatbot 在接入时、每次运营命令刷新时、以及每小时拉一次；清单校验不通过时保留上一份能用的并告警。

```json
{
  "contract_version": "1.2",
  "packs": ["catalog"],
  "system": { "kind": "shop", "name": "Acuven Shop Demo", "version": "<提交 SHA 或版本号>" },
  "identity": {
    "webchat_token": true,
    "verify": ["shop_verify_by_order"]
  },
  "capabilities": [
    {
      "name": "shop_verify_by_order",
      "description": "Verify a customer by order number and the phone number used to place it.",
      "risk": "read",
      "requires_customer": false,
      "input_schema": {
        "type": "object",
        "properties": {
          "order_no": { "type": "string", "maxLength": 32 },
          "phone": { "type": "string", "maxLength": 20 }
        },
        "required": ["order_no", "phone"],
        "additionalProperties": false
      }
    },
    {
      "name": "shop_browse",
      "role": "catalog.browse",
      "title": { "en": "Browse products", "zh": "按分类看商品" },
      "description": "Without category: the categories with something in stock, and how many products in each. With category: the products in stock in it, a page at a time.",
      "risk": "read",
      "requires_customer": false,
      "input_schema": {
        "type": "object",
        "properties": {
          "category": { "type": "string", "maxLength": 100 },
          "page": { "type": "integer", "minimum": 1 }
        },
        "additionalProperties": false
      }
    },
    {
      "name": "shop_search_products",
      "role": "catalog.search",
      "title": { "en": "Search products", "zh": "搜索商品" },
      "description": "Search the catalogue by product name or code, a page at a time, with price and availability.",
      "risk": "read",
      "requires_customer": false,
      "input_schema": {
        "type": "object",
        "properties": {
          "query": { "type": "string", "maxLength": 100 },
          "page": { "type": "integer", "minimum": 1 }
        },
        "required": ["query"],
        "additionalProperties": false
      }
    },
    {
      "name": "shop_product",
      "role": "catalog.item",
      "description": "One product: description, variants, price and stock.",
      "risk": "read",
      "requires_customer": false,
      "input_schema": {
        "type": "object",
        "properties": { "item": { "type": "string", "maxLength": 100 } },
        "required": ["item"],
        "additionalProperties": false
      }
    },
    {
      "name": "shop_order_status",
      "description": "Status, items and shipping progress of one of the customer's own orders.",
      "risk": "read",
      "requires_customer": true,
      "input_schema": {
        "type": "object",
        "properties": { "order_no": { "type": "string", "maxLength": 32 } },
        "required": ["order_no"],
        "additionalProperties": false
      }
    },
    {
      "name": "shop_request_refund",
      "description": "Submit a refund request for items of the customer's own paid order. Staff review it in the shop admin.",
      "risk": "write_confirm",
      "requires_customer": true,
      "input_schema": {
        "type": "object",
        "properties": {
          "order_no": { "type": "string", "maxLength": 32 },
          "items": {
            "type": "array", "maxItems": 20,
            "items": {
              "type": "object",
              "properties": {
                "order_item_id": { "type": "string", "maxLength": 32 },
                "quantity": { "type": "integer", "minimum": 1 }
              },
              "required": ["order_item_id", "quantity"],
              "additionalProperties": false
            }
          },
          "reason": { "type": "string", "maxLength": 300 }
        },
        "required": ["order_no", "items"],
        "additionalProperties": false
      }
    }
  ]
}
```

上面查订单与退款两项没有写 `role`，只用来示范格式；要做订单包、退款包的，输入照 §12.6。

字段：

| 字段 | 规则 |
| --- | --- |
| `contract_version` | 本契约版本，`1.x`，从 `1.1` 起；Chatbot 不认识主版本时拒绝整份清单 |
| `packs`、`capabilities[].role` | 可选，`1.2` 起。做了哪些能力包、这项能力担任哪个角色，见 §12。写错了只当没写 |
| `capabilities[].contact` | 可选，`1.4` 起，只有 §12.9 的三个角色看。写错了只当没写 |
| `system.kind` | 系统的种类，`^[a-z][a-z0-9]{1,15}$`，不含下划线，例如 `shop`；要与接入时登记的种类相同 |
| `system.name` | 必填，1～100 字；`system.version` 可选 |
| `capabilities[].name` | `^[a-z][a-z0-9_]{2,47}$`，以 `system.kind` 加下划线开头（`shop_`、`crm_`…），一个系统内唯一；名字一旦用过不改含义（改含义就换名） |
| `title` | 可选，多语言（`en`、`zh`、`ms`，各 100 字内），给工作台与配置界面显示；写错了只当没写，不影响整份清单 |
| `description` | 给模型看的说明，英文，写清楚何时用、返回什么；不写「先问顾客」之类的流程要求——流程由 `risk` 决定（§5） |
| `risk` | `read`（只读）/ `write_low`（低风险写入）/ `write_confirm`（需人确认）。系统按 E-05 自己定级：退款、改价、调库存、取消已付款订单一类必须是 `write_confirm` |
| `requires_customer` | `true` 时只有对话带有效顾客身份才会被调用（§6） |
| `confirmable` | 可选，仅 `write_low` 有意义：`true` 表示这项能力也支持 §5.3 的「提出—确认」模式，租户才能把它收紧成 `write_confirm` |
| `input_schema` | JSON Schema 子集：顶层 `object`、`additionalProperties: false`；属性类型限 `string`（须有 `maxLength`）、`integer`、`number`、`boolean`、`enum`、`array`（须有 `maxItems`）。`array` 的元素可以是上述标量，或**一层**对象（对象的属性只能是标量，同样 `additionalProperties: false`），用来表达「商品 + 数量」这类成组输入；不允许更深的嵌套、不允许 `$ref`；任何层级都不能出现 §4.3 的保留字段名。能用的关键词只有：`type`、`properties`、`required`、`additionalProperties`、`items`、`enum`、`minLength`、`maxLength`、`minimum`、`maximum`、`minItems`、`maxItems`、`title`、`description`；有 `enum` 的 `string` 可以不写 `maxLength`。属性名是 1～64 个字母、数字或下划线，不以数字开头；`enum` 是 1～50 个字符串或 1～50 个整数，不混用；关键词只能用在合适的类型上 |
| `identity.verify` | 该系统提供的渠道核验能力名（§6.2），这些能力的 `risk` 必须是 `read`，且 `requires_customer: false` |
| `identity.phone` | 可选，`1.5` 起。`true` 表示做了 §6.2 的「按来信号码认人」。没写或写错，只当没做，不影响整份清单 |

**上限**（超出的整份清单不收）：清单 256 KB；能力 50 项；`description` 1,000 字。

除了 `title`、`packs`、`role`、`contact` 与 `identity.phone`，清单里有任何一处不合规则，整份不收，Chatbot 继续用上一份好的。

## 4. 调用

### 4.0 预览（只用于写入）

`POST {base_url}/acuven-support/v1/preview/{capability_name}`（签名，Chatbot → 业务系统）。`write_low` 与 `write_confirm` 的能力**都必须实现**。

- 请求与 §4.1 相同，只是没有 `invocation_id` 与 `preview_token`。**不得改变任何东西**。
- 带联系方式的能力（§12.9）多 `contact_given`、`address_given`，只说填了没有，不带内容。
- 可以办，HTTP `200`：`{"status": "ready", "summary": "…", "preview_token": "…"}`。`summary` 用 `conversation.locale` 的语言写清楚改什么、多少钱，500 字内，原样显示在顾客的确认卡上；`preview_token` 可选，512 字内，业务系统自己定，调用时原样带回。顾客可能隔一阵才确认，网页最多 10 分钟、WhatsApp 最多 30 分钟；这段时间内 `preview_token` 都要认得，不能只因为隔了一阵就答 `CONFLICT`。
- 不能办，HTTP `200`：`status` 为 `error`，同 §4.2。例如过了退款期；已经有同一项申请在处理的，答 `CONFLICT`。退款这类有订单的，**照那张单判断，不看是谁提的**：同一位顾客可能一次用会员编号、一次用单据级编号（§6.2），Chatbot 认不出是同一个人。调用时先认 `invocation_id`：同一个的，照原来的结果答（§4.3）；是新的，才照那张单再核对一遍，已有别的申请在处理就答 `CONFLICT`。
- 单独一个地址，不是在调用里加「只预览」的字段：双方都必须忽略不认识的字段，漏做的系统会把预览当成真的执行。

### 4.1 请求

`POST {base_url}/acuven-support/v1/invoke/{capability_name}`（签名，Chatbot → 业务系统），超时默认 8 秒。

```json
{
  "contract_version": "1.2",
  "invocation_id": "0193b1f2-....",
  "tenant_ref": "acuven-shop-demo",
  "source": { "service": "acuven-chatbot", "instance": "demo" },
  "conversation": { "id": "c_...", "channel": "webchat", "locale": "zh" },
  "customer": { "subject": "member:1024", "verified_via": "webchat_token", "verified_at": "2026-11-26T08:00:00Z" },
  "risk": "read",
  "input": { "order_no": "AS-20261126-0007" }
}
```

- `risk`：这一次生效的级别，即租户收紧之后的。业务系统照它执行：清单里是 `write_low`、这里是 `write_confirm`，就走 §5.3 的「提出—确认」。
- `preview_token`：预览给过的才有，原样带回。业务系统凭它认出内容在预览之后变了没有，变了就答 `CONFLICT`，不执行。

- `invocation_id`：UUIDv7，Chatbot 生成，是幂等键。
- `source`：调用来源（E-04「写操作带来源」）：`service` 固定为 `acuven-chatbot`，`instance` 为 `demo` 或 `production`。业务系统应把它与 `invocation_id`、`conversation.id` 一起写进自己的审计记录。
- `customer`：没有有效身份时为 `null`。`verified_via` 是 `webchat_token`、`whatsapp_phone`（`1.5`，按来信号码认出的）、核验能力的名字，或 `acceptance`（只有验收命令用；业务系统只对事先准备的测试会员认它）。`subject` 是业务系统自己的顾客标识（由令牌、来信号码或核验得来，§6），Chatbot 原样回传，不解释；1～128 个可见的 ASCII 字符，不含空格。
- `input`：模型给出的参数，已按 `input_schema` 校验。
- `contact`、`address`：`1.4` 起，只送给 §12.9 的三个角色；顾客自己填的，模型看不到。

### 4.2 响应

业务结果一律 HTTP `200`，靠 `status` 区分：

| `status` | 含义 | 其它字段 |
| --- | --- | --- |
| `ok` | 完成 | `data`（给模型看的结果，JSON，≤ 16 KB）、可选 `display`（给顾客看的简短文字，1,000 字内） |
| `pending_confirmation` | 已提出，等有权人员确认（只对 `write_confirm`） | `pending_id`、`summary`（具体变更的人话描述，会原样给顾客看，500 字内）|
| `verified` | 核验成功（只对凭据核验能力） | `subject`、可选 `display_name` |
| `link_issued` | 已生成登录链接（只对登录链接核验能力） | `url`（一次性）、`expires_at`；结果经 §7.2 回调 |
| `error` | 业务上不成 | `error.code`、`error.message`（可给顾客看，500 字内）、`error.retryable` |

`error.code` 取值：`INVALID_INPUT`、`NOT_FOUND`、`NOT_ALLOWED`（例如过了退款期限）、`CUSTOMER_REQUIRED`、`VERIFY_FAILED`、`CONFLICT`、`UNAVAILABLE`。以后增加的代码也只用 1～32 个大写字母或下划线。

- 不是这个顾客的订单或申请，答 `NOT_FOUND`，与真的没有一样，免得让人猜出它存不存在（`1.1` 写的是 `NOT_ALLOWED`）。
- `requires_customer` 的能力收到没有身份的调用，答 `CUSTOMER_REQUIRED`。
- 担任角色的能力，`data` 照 §12 写；不合格式的，Chatbot 当作暂时查不到。

格式的限制（§4.0 与本节都一样）：整个应答不超过 20 KB，不压缩，不跳转；`pending_id` 1～128 字。超出的，写入会被当成「不知道办成没有」。

HTTP 层：`401` 签名失败；`404` 能力不存在；`5xx` 或超时 = 系统不可用。Chatbot 对 `5xx`/超时只在 `risk=read` 时重试一次；写入不自动重试，需要重试时用**同一个** `invocation_id`。

### 4.3 幂等与保留字段

- 业务系统对同一 `invocation_id` 至少 24 小时内返回同一结果，不重复执行；写入能力必须做到，只读能力建议做到。
- 保留字段名（不能出现在 `input_schema` 里，Chatbot 发现就拒绝整份清单）：`tenant`、`tenant_id`、`tenant_ref`、`customer`、`customer_id`、`subject`、`user_id`、`member_id`、`conversation_id`、`invocation_id`、`idempotency_key`。身份与租户只经 §4.1 的服务端字段传递，模型填不了（E-04、R-3.6、R-5.5）。
- 核验能力例外：它的输入就是顾客提供的凭据（如订单号与下单电话），由业务系统判断真伪；但它的输入里同样不能有上述保留字段。

## 5. 风险级别与执行规则

### 5.1 谁决定

业务系统在清单里定级；租户只能收紧（`read` 不能变成写，`write_low` 在 `confirmable: true` 时可收紧成 `write_confirm`，任何能力都可以关掉），不能放宽（R-3.2）。收紧与关闭立即生效并记录（R-3.5）。

### 5.2 执行规则

| 级别 | Chatbot 做什么 |
| --- | --- |
| `read` | 模型提出后直接调用 |
| `write_low` | 先向业务系统要预览（§4.0），把 `summary` 给顾客看，他确认后才调用。由代码强制，不靠模型判断（Q-19）。网页：出确认卡，要**按「确认」**，打字不算。WhatsApp（`1.5`）：发一条消息，按「确认」按钮，或只打「确认」「Confirm」「Sahkan」，都算；「好的」与语音不算。凭来信号码认出的，调用前重新认一次人，不是同一位就不调用 |
| `write_confirm` | 同样先给顾客看、他确认了才调用；而且只能「提出」：调用后业务系统返回 `pending_confirmation`，Chatbot 把 `summary` 告诉顾客「已提交，等工作人员确认」；结果经 §7.1 回调回来再告知顾客 |

### 5.3 需人确认：谁确认、在哪确认

定为（Q-07）：**在业务系统自己的后台确认，由业务系统按自己的权限判断谁是「有权人员」**。理由：

- 有权人员、审批权限、审计都在业务系统里，Chatbot 不需要复制一套角色权限；
- 网店现成就有「退款申请 → 管理员审核批准或拒绝」（`acuven-shop/docs/REQUIREMENTS.md`「访客与会员流程」第 6 条），样板可以直接接上。

流程：

1. 模型提出 `write_confirm` 能力 → Chatbot 要预览、请顾客确认（§5.2）→ 顾客确认 → Chatbot 调用（带 `invocation_id`）。
2. 业务系统建一条待确认单（展示具体变更：哪张单、哪些商品、多少钱），返回 `pending_confirmation` 与 `pending_id`。
3. 有权人员在业务系统后台批准或拒绝；业务系统执行或不执行，写自己的审计。
4. 业务系统回调 Chatbot（§7.1），Chatbot 通知顾客。WhatsApp 24 小时窗口已过时，按模板白名单发通知；没有可用模板就记在对话里，等顾客下次来时告知，并在工作台显示。WhatsApp 上告知之前先重新认一次人（§6.2）：不是同一位的不说，只在工作台写明；凭资料核对、已经过期的，只说「有结果了，请再报一次资料」。
5. Chatbot 的工作台只显示待确认单的状态，不提供确认按钮（DESIGN §8.4）。

## 6. 顾客身份

### 6.1 网页聊天窗口：宿主系统签发的短时效令牌

- 宿主系统**后端**签发 JWT（必须用 HS256，密钥 = 该网页渠道的身份令牌密钥，按渠道分发、支持新旧两把并存）。前端不持有密钥。
- 必需声明：`iss` = 网页渠道的 `site_key`；`aud` = `acuven-chatbot`；`sub` = 宿主系统里的顾客标识（即 §4.1 的 `customer.subject`）；`iat`；`exp` ≤ `iat` + 600 秒；`jti`。可选：`name`、`locale`。
- Chatbot 校验签名、`iss`/`aud`、过期、`jti` 不重复使用，然后把顾客身份绑到这次聊天会话；令牌快过期前聊天窗口向宿主系统再要一个。
- 身份在开对话时定下，之后不变：登录之前的匿名对话不会变成会员的，登录后另开一段。
- 顾客在宿主系统登出：宿主前端调用 `AcuvenChat.q.push(["logout"])`，窗口立即结束这段对话。**一定要调用**：不调用的话，一直开着的窗口最多 10 分钟内仍显示前一个人的对话。
- 没有令牌 = 匿名访客：只能用 `requires_customer: false` 的能力（R-5.2）。

### 6.2 渠道（WhatsApp）：来信号码，或业务系统的核验能力

顾客要用 `requires_customer` 的能力时才认人；认出之后，身份过期后的下一句、确认后送出之前、告知结果之前，会再问一次。业务系统做了「按来信号码认人」的，先用它；对不上，才请顾客提供资料核对。两种至少做一种，WhatsApp 才用得上要身份的能力。做了不等于打开：每一种都要通过验收，再由运营者打开。

**一、按来信号码认人（`1.5`，Kelvin 2026-12-31 定，取代 B-05 在 WhatsApp 上的写法）**

`POST {base_url}/acuven-support/v1/identify/phone`（签名，Chatbot → 业务系统）。清单里写 `"identity": {"phone": true}` 表示有做。

```json
{ "contract_version": "1.5", "tenant_ref": "acuven-shop-demo",
  "source": { "service": "acuven-chatbot", "instance": "demo" },
  "conversation": { "id": "c_...", "channel": "whatsapp", "locale": "zh" },
  "phone": "+60123456789" }
```

HTTP `200`，只有两种答复：

```json
{ "status": "matched", "subject": "member:1024" }
{ "status": "not_matched" }
```

`phone` 是 `+` 加国家码的整个号码，来自 WhatsApp 签过名的来信，不是顾客打的，也不是模型填的。业务系统要做到：

1. **比整个号码**，连国家码一起，不能只比后几位。存的号码没有国家码的，照自己的预设国家补上再比；补不了的当作对不上。
2. 刚好一位才答 `matched`。没有、有几位、那位已停用，都答 `not_matched`，不说是哪一种。停用的也算一位：一位在用、一位停用，也是对上几位。
3. 知道某个号码没有验证过、几个人共用，或顾客说过不要这样认的，可以答 `not_matched`。
4. `subject` 与 §6.1 的 `sub` 是同一套编号：同一位会员从网页来、从 WhatsApp 来，答一样的。同一位每次都答同一个。**不能拿电话号码当 `subject`**。
5. 不改任何资料，不新建顾客。号码只用来认人，不存成新资料，不用来发广告。
6. 限流，并记进自己的审计。超过时答 HTTP `429` 或 `503`，**不能答 `not_matched`**，否则顾客会被请去报资料。

Chatbot 收到 5xx 或超时，重试一次；仍不行，或答复不是上面两种，当作**系统暂时查不到，不是对不上**，也不改用核验能力。

**二、核验能力**

业务系统在 `identity.verify` 里列出。v1 定义两种形态，先做凭据核验，登录链接留给需要账号级身份的系统（如阶段 3 的 CRM、ERP）按契约 1.x 补（Q-05）：

- **凭据核验（challenge）**：顾客在对话里提供该系统现成的查询凭据，业务系统判断真伪并返回 `verified` 与 `subject`。网店的例子：订单号 + 下单电话（网店现有的游客查单方式）。手机号单独不能作为凭据（B-05）；WhatsApp 发送方号码也不能被当作凭据之一自动填入。
  - 输入的每一项都要是文字（有别的类型的，这项核验打不开），而且由顾客自己在这段对话里打出来。Chatbot 照他打的写法送，例如 `012-345 6789`，由业务系统自己整理；没有真的出现在他的话里的，不送。
  - 凭订单号核对，证明的只是「能看这一张单」：`subject` 答单据级的，例如 `guest_order:SO-1024`，不答会员的。这个 `subject` 之后只查得到、退得了这一张单，`orders.list` 也只列它。同样的凭据每次答同一个。
  - 对不上一律答 `VERIFY_FAILED`，不说是订单号错、电话错，还是没有这张单。
  - 号码已经认出是谁的，不再收凭据。
  - 失败次数：同一个来信者在同一个渠道，一小时内 5 次 `VERIFY_FAILED`，就不再核对、转给同事；换了对话也接着数。业务系统自己也要限流，超过时答 `UNAVAILABLE`，不算核对失败。
- **登录链接（login_link）**：Chatbot 调用核验能力得到一个一次性链接（业务系统生成，绑定 `invocation_id`，10 分钟有效），发给顾客；顾客在业务系统网页上登录（用该系统已有的登录与二次验证）；业务系统经 §7.2 回调把 `subject` 交给 Chatbot。

### 6.3 有效期与范围

- 认出或核验的结果只绑定**本次对话**，不跨对话、不跨渠道生效（R-5.4）。凭来信号码认出的，换一段对话就重新问一次，不沿用上次的答复。
- 过期规则（Q-06）：距最后一条消息空闲 30 分钟或核验后满 4 小时，先到为准。过期后要重新认人或核验。WhatsApp 上过期后的下一句，先认人，再让模型看旧对话；不是同一位就另开一段（[DESIGN_WHATSAPP_IDENTITY.md](DESIGN_WHATSAPP_IDENTITY.md) 3.4）。
- 网页令牌身份随令牌刷新延续，宿主系统停止续签即失效。
- 「同一顾客的跨渠道对话显示在一起」（R-1.4）只用于人工接手界面的显示，不授予任何能力调用。

## 7. 回调（业务系统 → Chatbot）

地址前缀：`https://{chatbot 实例域名}/acuven-support/v1/callbacks/`，用业务系统 → Chatbot 方向的密钥签名（§2）。Chatbot 按 `callback_id` 去重，重复回调返回同一结果；成功 `200`，签名失败 `401`，Chatbot 不可用时业务系统按退避重试至少 24 小时。

### 7.1 确认结果

`POST .../callbacks/confirmation`

```json
{ "callback_id": "…", "invocation_id": "…", "pending_id": "…",
  "outcome": "approved", "message": "Refund of RM 59.00 approved." }
```

- 请求体不超过 8 KB；`callback_id` 1～64 个可见的 ASCII 字符。
- 找不到这个 `invocation_id`，或它不属于签名的这个接入：`404`。
- 同一个结果再来一次：`200`。已经有结果、又来一个不同的：保留先到的，答 `200`。

`outcome`：`approved` / `rejected` / `expired`；`message` 可给顾客看，500 字内。

### 7.2 核验完成（登录链接形态）

`POST .../callbacks/identity`

```json
{ "callback_id": "…", "invocation_id": "…", "subject": "member:1024", "display_name": "Tan" }
```

Chatbot 检查 `invocation_id` 属于一次未过期、未用过的登录链接核验，然后把身份绑到那次对话。

### 7.3 购物车已付款（`1.3`）

`POST .../callbacks/order-paid`

```json
{ "callback_id": "…", "link": "c_5f0c9b7e2a4d4c1f8e3b6a9d7c2e1f40", "order": "SO-1024", "paid_at": "2026-12-30T08:15:00Z" }
```

- 只给经 §12.8 的链接下的单用。`link` 是当时答的编号，`order` 是订单的 `ref`；收款公司通知到账以后才发，不带金额、姓名与地址。
- Chatbot 只在原来那段对话里说「这张单已付款」。**一条链接只说一次**，说的是最先付款的那张单：链接可能被转给别人，别人的单不该一直报给原来的顾客。之后再来的照记、不说，答 `200`。成绩单要的金额与退款不靠这个回调，做成绩单时另定。
- 找不到这个 `link`（包括过了 7 天已经删掉的），或它不属于签名的这个接入：`404`，不用重试。其余照 §7.1。

## 8. 网页聊天窗口嵌入

```html
<script src="https://{chatbot 实例域名}/widget/v1/loader.js" async
        data-site-key="ws_xxx"></script>
<script>
  window.AcuvenChat = window.AcuvenChat || { q: [] };
  // 宿主系统后端签发 §6.1 的令牌。会被多次调用，每次都要给新签的。
  // 没人登录（这里约定后端答 204）才返回 null；出错要抛出，不能当成没登录，否则会员的对话会被丢掉
  AcuvenChat.q.push(["identityProvider", async () => {
    const r = await fetch("/api/support/chat-token", { credentials: "include" });
    if (r.status === 204) return null;
    if (!r.ok) throw new Error("chat token unavailable");
    return await r.text();
  }]);
  // 顾客登出时：AcuvenChat.q.push(["logout"]);
</script>
```

- 聊天窗口在 Chatbot 域名下的 iframe 里运行，宿主页面拿不到对话内容与 Chatbot 的会话凭据；宿主页面只经 `postMessage` 传令牌与 `logout`。
- 只有渠道「允许的来源域名」能嵌入窗口，由 `frame-ancestors` 挡。窗口发的请求来自它自己的 iframe，`Origin` 是 Chatbot 的域名，看不出嵌在哪里；所以接口另外只收窗口同源发来的请求，不给跨域许可。见 [DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) 第 3 节。
- 会员身份照 [DESIGN_INTEGRATION.md](DESIGN_INTEGRATION.md) 第 5 节在做。做好、而且对接业务系统的总开关打开之前，只有匿名访客：`identityProvider` 等命令收下但不处理，网站可以先照上面写好。
- 每一页都要放：会员走到没放取令牌函数的页面打开窗口，会被当成没登录。
- 匿名访客按来源 IP 与浏览器会话限流；超过限额提示稍后再试。
- 宿主系统需要做的：签发令牌的后端接口；页面里加上面两段；在 CSP 里允许 Chatbot 域名的 `script-src` 与 `frame-src`。

## 9. 版本

- `contract_version` 为 `主.次`。次版本只加可选字段、新错误码、新能力形态；双方都必须忽略不认识的字段。主版本变化要两边同时升级。例外：`1.2` 把「不是本人的订单」由 `NOT_ALLOWED` 改成 `NOT_FOUND`，因为还没有系统实现过 `1.1`，直接改。
- 每次契约修订在本文件头部记版本与批准情况；已登记的系统侧任务引用它当时依据的版本。

## 10. 现有 CRM、ERP 客户端怎么逐步改成按契约对接

现状（DESIGN §2、§4）：零售机器人直接用 ERP、CRM 的管理员邮箱密码换 JWT 调它们的业务接口（`services/api_client.py`、`erp_client.py`、`crm_client.py`），身份只认渠道号码；CRM 关联走 J-04 的专用签名接口。

迁移按「对方先提供、我方再切换、最后删除」三步走，每个系统单独进行（阶段 3）：

1. **对方提供契约端点**（在 `erp_os`、`acuven_crm_demo` 仓库登记任务）：把现在零售机器人用到的 12 个工具（10 个 `erp_*`、`crm_lookup_customer`、`crm_create_lead`）按本契约声明成能力，定好风险级别（例如开单、开电子发票、开红字发票按 E-05 判断是否 `write_confirm`），实现调用接口与核验能力；不再需要给 Chatbot 一个管理员账号。
2. **Chatbot 切换**：Demo 租户为零售机器人接上这两个系统的 integration，机器人配置从本地工具名换成契约能力名；跑完零售剧本的真机演示。零售分两次换：先换看商品的几个（商品包，`requires_customer: false`，WhatsApp 可用），查单、退款等 §6.2 做好后再换，下单还要等填称呼与地址的设计；这之间 ERP 给的商品 `ref` 就是它的商品编号，旧的下单工具才接得上。Demo 的「手机号即身份」在这一步改为照 §6.2 认人（Q-09）：现在的做法容许差几位国家码、对上几位全部都算，不合 §6.2。
3. **删除**：删掉 `tools/erp.py`、`tools/crm.py`、`services/erp_client.py`、`services/crm_client.py` 及其配置项与测试。

CRM 关联（原 CRM 收件箱，J-04；按 [DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) 切换后 CRM 只收只读副本、提供负责人与登录令牌，不再发回复）：在第 1 步之后改为按本契约 §2 的签名格式、挂在 `/acuven-support/v1/` 下的「CRM 关联」扩展（契约 `1.x` 增加），范围以那份设计第 7 节为准，两边同时切换；切换前现有 `/internal/crm/owner` 与 `/internal/chatbot/events` 原样保留（CRM 发回复的四个接口不等到阶段 3，由 CHAT-TASK-153 删除）。

Stock Core（含原 Inventory 的平台渠道能力）的接法等它深度融合（C-21）后期再定；它只按本契约开放能力（如查库存、查平台订单状态），不新增平台聊天渠道（Q-24）。

## 11. 业务系统接入清单

- [ ] 实现 `GET /acuven-support/v1/manifest`，能力定级符合 E-05
- [ ] 实现 `POST /acuven-support/v1/invoke/{name}`，写入能力按 `invocation_id` 幂等
- [ ] 实现 `POST /acuven-support/v1/preview/{name}`：每个写入能力都要有，不改变任何东西
- [ ] 验 Chatbot 的签名、对 Chatbot 的回调签名，两把密钥都支持新旧并存
- [ ] `write_confirm` 能力：后台有待确认单的列表与批准/拒绝，确认后回调
- [ ] 网页聊天：签发令牌的后端接口、嵌入脚本、CSP
- [ ] WhatsApp 要用订单、退款这类要身份的能力的：按来信号码认人（§6.2），或至少一种核验能力，都带限流
- [ ] 做按来信号码认人的：自己的测试要证明比的是整个号码、对上几位答 `not_matched`、不新建顾客；并准备一个登记在第一个测试会员名下的号码，和一个登记在两个测试账户名下的号码（不可能重复的系统说明一声）
- [ ] 做凭据核验的：准备一组对得上的测试凭据，那张单属于第一个测试会员，而且他名下还有另一张单。验收会查：答的 `subject` 不是他的会员编号，用它只列得出这一张单，查另一张答 `NOT_FOUND`
- [ ] 在自己的仓库登记以上任务；Chatbot 侧只需运营命令接入，不改代码
- [ ] 声明做了哪些能力包，每个角色照 §12 的输入与答案
- [ ] 做订单包、退款包的：准备两个测试会员，各一张已知订单：第一位的那张还能退款，第二位的那张已经有一张退款申请（只做订单包的不用申请）
- [ ] 做运费包的：告诉运营者一个送得到、一个送不到的地方（全国都送的说明一声）
- [ ] 做下单链接包的：同时要有商品包；把链接会用到的域名告诉运营者登记；网站要让 Chatbot 的验收程序打得开（`User-Agent` 是 `AcuvenSupport-LinkCheck`）；付款后照 §7.3 回调
- [ ] 做登记、报价要求、报修包的：自己的测试要证明预览时什么都没有记下，接入时告诉运营者
- [ ] 跑过 Chatbot 的验收命令并通过（DESIGN_CAPABILITY_PACKS 第 6 节；命令做好之后才能跑）；没通过的包打不开

## 12. 能力包（1.2 起）

起因与取舍见 [DESIGN_CAPABILITY_PACKS.md](DESIGN_CAPABILITY_PACKS.md)。1.1 只管怎么连，这一节管连上以后至少要能做什么。

### 12.1 包与角色

一个包是一组**角色**。能力照旧用业务系统自己的名字（`shop_…`），另外写明担任哪个角色：

```json
{
  "contract_version": "1.2",
  "packs": ["catalog", "orders", "refunds"],
  "capabilities": [
    { "name": "shop_browse", "role": "catalog.browse", "risk": "read", "requires_customer": false, "…": "…" }
  ]
}
```

| 包 | 角色 | 级别 | 要身份 | 做什么 |
| --- | --- | --- | --- | --- |
| `catalog` | `catalog.browse` | 只读 | 否 | 不带分类：列分类。带分类：列这一类有货的商品 |
| | `catalog.search` | 只读 | 否 | 按字搜商品 |
| | `catalog.item` | 只读 | 否 | 一个商品的规格、价格、库存 |
| `orders` | `orders.list` | 只读 | 是 | 顾客本人最近的订单 |
| | `orders.status` | 只读 | 是 | 一张单的内容与状态 |
| `refunds` | `refunds.request` | 需人确认 | 是 | 申请退款 |
| | `refunds.status` | 只读 | 是 | 申请办到哪了 |
| `delivery`（`1.3`） | `delivery.quote` | 只读 | 否 | 送到某地多少钱、几天 |
| `ordering`（`1.3`） | `ordering.link` | 只读 | 否 | 给商品与数量，拿购物车链接 |
| `enquiry`（`1.4`） | `enquiry.submit` | 低风险 | 否，带联系方式 | 把需求交给店家跟进 |
| `quotes`（`1.4`） | `quotes.request` | 低风险 | 否，带联系方式 | 提交报价要求 |
| `service`（`1.4`） | `service.report` | 低风险 | 否，带联系方式 | 报修或投诉 |
| `booking` | 只留名字 | | | 预约。这次声明了当作不认识，忽略 |

表里的角色都是必须的。

### 12.2 怎么判断一个包合不合格

**按包判，不拖累整份清单。** 包不合格时，清单照收，别的能力照用；缺的只是这个包。

| 情况 | 怎么办 |
| --- | --- |
| 缺角色；一个角色两项能力担任；级别或身份与表里不同；缺必须的输入 | 这个包不合格 |
| 有 `role`，但没有声明它的包 | 当作声明了，照样判 |
| 不认识的包、不认识的角色 | 忽略，当作没写 |
| `packs`、`role` 写成别的类型 | 当作没写，记进检查结果 |

包不合格，**只挡新的打开**。已经打开的能力继续用，并提醒运营者；它自己变松才照 DESIGN_INTEGRATION 的 I-3 暂停。

原因：存着的清单每次读都会用当时的规则再判一次。整份不收的话，规则一上线，正在用的能力会全部停掉。

### 12.3 不能绕过

- 接入时，运营者写明这个系统**应该有哪些包**。清单里没有的，检查结果里一直标着缺。
- 没有角色的能力照 1.1 用，但打开时运营者要另外确认「这是包以外的功能」，记下谁、何时。
- 已经打开的能力，后来丢了 `role` 或换成另一个，当作**变松**，照 DESIGN_INTEGRATION 的 I-3 暂停，等运营者再看。原来没有、后来加上的，不暂停。为此要记下打开时的角色，并把 `role` 放进核对码。
- Chatbot 仍收 1.1 的清单。它没有角色，所以每一项都走上面第二条。

有角色的能力照下面写。可以多收可选的输入，可以多给字段；多给的字段聊天这边丢掉，不给 AI。

### 12.4 共同的规则

| 规则 | 为什么 |
| --- | --- |
| 编号 `ref`：1～100 个字符，只用字母、数字和 `.` `_` `:` `-` | 它会放进选项里，不能夹带句子。网店的编号最长 100 |
| 名字 `name`：一定有 `en`；对方有 `zh`、`ms` 的名字就都给。每个最长 200 字，单行 | 顾客会中途换语言，网站的语言也不等于顾客打字的语言。没有的语言由 AI 照英文说，不另编品名 |
| 钱：`{"amount": "18.90", "currency": "MYR"}`，`amount` 是文字 | 免得小数走样 |
| 一页最多 10 条，次序固定。`total` 是全部有几条，`page`、`pages` 说在哪一页 | 只看到 10 个就说「只有 10 个」，以前真的发生过 |
| 整份答案照旧不超过 16 KB | 契约 1.1 已有 |

**当轮给 AI 的是完整的一页，不减。** 导演台与历史各只留 2,000 字，超过时只减那两份：

- 一页的：从最后整条地去掉，写明「还有几条没留下」。第 2 页照样从第 11 条起，不会跳过。
- 单个商品或订单的：先去掉说明，再从最后去掉规格或订单行，写明少了几条。
- 都不从中间切断，也不显示成「没有」。业务系统不用管这个数。

**商品包的「没找到」。** `status` 仍是 `ok`，`items` 是空的，并给 `suggestions`：最多 5 个分类，先给相近的，没有相近的就给有货的大类。店里只要有一款有货，`suggestions` 就不能空。订单与退款没有这一条，空的就是没有。

**不是本人的订单**，答 `NOT_FOUND`，与真的查不到一样。1.1 写的是 `NOT_ALLOWED`，两种答复让人猜得出订单存不存在；查订单、查申请时，聊天这边收到 `NOT_ALLOWED` 也说同一句话；预览退款时它可能是「过了期限」，照对方给的原因说。

### 12.5 商品包

| 角色 | 必须收的输入 | 可以不填 |
| --- | --- | --- |
| `catalog.browse` | | `category`（分类的 `ref`）、`page`（从 1 起） |
| `catalog.search` | `query`（1～100 字） | `page` |
| `catalog.item` | `item`（商品的 `ref`） | |

不带 `category`，答分类，**连同下一层**：

```json
{ "kind": "categories", "uncategorised": 0, "total": 5, "page": 1, "pages": 1,
  "items": [
    { "ref": "15", "name": {"en": "Personal Care"}, "available_items": 38,
      "children": [ {"ref": "16", "name": {"en": "Oral Care"}, "available_items": 8} ] }
  ] }
```

带 `category`，或搜索，答商品（这两个例子都只列一条示意，真的要列满）：

```json
{ "kind": "products", "total": 8, "page": 1, "pages": 1,
  "items": [
    { "ref": "301", "name": {"en": "Colgate Total 150g"},
      "price": {"amount": "12.90", "currency": "MYR"}, "tax": "included",
      "stock": "in", "quantity": 40, "restricted": null, "offer": "Buy 2 save RM 3" }
  ],
  "suggestions": [] }
```

`catalog.item` 答一个商品：上面的字段，加上 `description`（500 字内）与 `variants`。每个规格有自己的 `ref`、`name`、`price`、`stock`、`quantity`；没有规格就是空的。

| 规则 | 为什么 |
| --- | --- |
| `available_items` 是**有货的商品有几款**，含所有下层。不是件数 | 「30」会被读成 30 件 |
| 看某一类，**只列有货的**，含所有下层；`total` 就等于那一类的 `available_items` | 两个数不同，机器人两个都可能说 |
| 看大类时，直接挂在大类下的商品也在里面 | 不然会漏 |
| 搜索可以列缺货的，标明 `out` | 顾客问某一款，要能答「卖完了」 |
| 没有归类的商品，有货的有几款，放在分类那份答案的 `uncategorised`。必填，没有就写 0 | 免得悄悄漏掉 |
| `price` 是**现在买一件的单价**，不含运费、整单优惠、优惠券。有活动就写进 `offer`（100 字内） | 网店有满减与优惠券，结账的总额不一定等于单价相加；机器人要说「以结账为准」 |
| 规格价钱不同时，`price` 改给 `from` 与 `to` 两个钱 | 一件衣服几个尺码 |
| `tax` 是 `included`、`excluded` 或 `none`（这家不算税） | 网店不算税，写「含税」是假的 |
| `stock` 是 `in`、`low`、`out` 或 `bookable`；`quantity` 可以不给 | 有的商家不想让人知道还剩几件 |
| `bookable` 给没有库存的服务用（剪发、课程、检修），意思是「现在接受预订」，**不表示有空档**；不给 `quantity`。暂时不接的写 `out`。算进 `available_items` | 服务没有「有没有货」；说成有空档，顾客会白跑一趟 |
| `restricted` 必填，不受限制的写 `null`。其他值：`alcohol`、`otc_medicine`、`health`（奶粉、保健品）、`tobacco`（含电子烟）、`prescription` | 漏写与「不受限制」要分得开；依据见 [DESIGN_INDUSTRIES.md](DESIGN_INDUSTRIES.md) 6.1 |
| 分类可以写 `restricted`：整个分类（含下层）都是同一种才写。`suggestions` 里的分类也一样 | 没有打开的，聊天这边连分类也不提 |
| `tobacco` 与 `prescription` 的商品，业务系统**一律不给**，也不算进 `available_items`、`total`、`uncategorised` | 不能在聊天里卖。规则放在源头，数目才对得上 |
| 搜索要认英文名、对方有的其他语言名与编号；几个字分开写也要搜得到 | 顾客不会照着品名打 |
| 停售、不给顾客看的一律不出现 | 聊天这边不知道哪些不能说 |

聊天这边另外挡一次，不靠业务系统写对：

| 收到的 `restricted` | 怎么办 |
| --- | --- |
| `tobacco`、`prescription` | 拿掉，不给 AI，记告警 |
| `alcohol`、`otc_medicine` | 这个租户没有打开的，拿掉；打开的照给。默认没有打开 |
| `health` | 照给，去掉 `description` 与 `offer` |
| 不认识的值 | 当作没有打开，拿掉 |
| 没有这个字段 | 这份答案不合格式 |

- 上面的表对商品、有写 `restricted` 的分类与 `suggestions` 都用；分类没写的照给，因为它不是必填。
- 拿掉了的，另外告诉 AI 少了几个，免得它照 `total` 说「都在这里」；不说是什么商品。整页都被拿掉时，AI 说「有些商品不能在这里介绍，请问店家」，不说「没有」。问单个商品时被拿掉的，当作查不到。
- 次序：先查格式，再拿掉，最后才为导演台与历史减到 2,000 字；少了几个在那两份里也留着。
- **验收看拿掉之前的答案**，否则卖酒的店条数一定对不上。验收时看到 `tobacco` 或 `prescription`，商品包不过。

分类超过两层时，第三层起不列，款数算进第二层。

### 12.6 订单包与退款包

| 角色 | 必须收的输入 | 可以不填 |
| --- | --- | --- |
| `orders.list` | | `page` |
| `orders.status` | `order`（订单的 `ref`） | |
| `refunds.request` | `order` | `lines`：要退的几行，每行 `line` 与 `quantity`，不填是整单；`reason`（500 字内） |
| `refunds.status` | `refund`（申请的 `ref`） | |

`orders.list` 答一页订单，每张有 `ref`、`ordered_on`、`status`、`total`（钱）。`orders.status` 再加：

```json
{ "ref": "SO-1024", "ordered_on": "2026-12-28", "status": "shipped",
  "lines": [ {"ref": "9001", "item": "301", "name": {"en": "Colgate Total 150g"}, "quantity": 2,
              "amount": {"amount": "25.80", "currency": "MYR"}} ],
  "total": {"amount": "25.80", "currency": "MYR"},
  "refunded": {"amount": "0.00", "currency": "MYR"},
  "refunds": [], "shipped_on": "2026-12-29", "carrier": null, "tracking": null, "delivered_on": null }
```

| 订单 `status` | 网店 | ERP |
| --- | --- | --- |
| `pending_payment` | 等付款 | 没有对应 |
| `preparing` | 已付款、未发货 | 草稿、已确认，一件都没发 |
| `partly_shipped` | 没有对应 | 发了一部分 |
| `shipped` | 已发货 | 全部发了 |
| `completed` | 已完成 | 没有对应 |
| `cancelled` | 已取消 | 已取消 |

- ERP 照**实际发货数量**判断，不照「已开票」：只发了一部分的单也能开票。
- **退款不放进订单状态**，另给已退多少（`refunded`）与各张申请（`refunds`）。合在一起，部分退款说不清，也会丢掉「已发货」。
- **`completed` 不等于送到了**。网店发货满 7 天会自动完成。真的知道送达日才给 `delivered_on`；机器人把下单日说成送达日，发生过一次。
- 退款申请这样答，订单里的 `refunds` 是一组同样的内容：

```json
{ "ref": "RF-88", "order": "SO-1024", "status": "submitted",
  "amount": {"amount": "12.90", "currency": "MYR"}, "submitted_on": "2026-12-30" }
```

- `status` 是 `submitted`、`approved`、`rejected` 或 `expired`；`amount` 是申请退多少。
- 提交申请时答的 `pending_id` **就是这张申请的 `ref`**，所以也守 `ref` 的规则。顾客接着问「办到哪了」才接得上。
- 能不能退、退多少，由业务系统在预览时判断，不写进机器人的提示词。

答案不合格式：聊天这边当作暂时查不到，记 error，不把残缺的给 AI。只有多余的字段不算错。

### 12.7 运费包（`1.3`）

`delivery.quote` 的输入，都列为可以不填：

| 输入 | |
| --- | --- |
| `state` | 马来西亚的州属，ISO 3166-2 代码 `MY-01`～`MY-16`。`description` 里要写出代码与州名的对照，AI 才填得对 |
| `postcode` | 文字，照顾客说的，**不核对真假**（Kelvin 2026-12-30 定） |
| `country` | 两个大写字母（ISO 3166-1），不填是 `MY`。清单里可以没有这一项：只送国内的不用做 |
| `lines` | 1～20 行，每行 `item`、`variant`、`quantity`，照 12.8。清单里可以没有这一项：运费不看商品的不用做 |

- 送马来西亚的，`state` 与 `postcode` 至少一个，两个都没有答 `INVALID_INPUT`；有州属的照州属算，不拿邮编去比对；离岛等地方运费不同的店，可以用邮编算得更准，认不得那个邮编就只看州属。只有邮编的由业务系统换算；换算不出是哪一州的，答 `INVALID_INPUT`，机器人改问是哪一州，不说邮编错了。`delivers: false` 只给真的不送的地方。别的国家只要 `country`。
- 清单里没有 `country` 的，外国地址聊天这边不去问，直接说只查得到国内的。
- 不收完整地址。

```json
{ "delivers": true, "pickup": false,
  "options": [
    { "ref": "standard", "name": {"en": "Standard delivery"},
      "fee": {"amount": "8.00", "currency": "MYR"}, "free_from": {"amount": "150.00", "currency": "MYR"},
      "estimated_days_min": 2, "estimated_days_max": 5 }
  ] }
```

| 规则 | 为什么 |
| --- | --- |
| 送不到：`delivers` 是 `false`，`options` 是空的。送得到的 `options` 不能空，最多 5 种 | 答空的，分不出「不送」与「出错了」 |
| `fee` 是顾客要付的运费，免运费写 `0.00`；算不出写 `null`，机器人说「结账时算」 | 猜一个数字，结账时对不上 |
| **没有 `lines` 时**，`fee` 是还没到免运费门槛的运费。运费要看重量、件数或买什么的，一律写 `null`，不能给首重价 | 顾客只问「送槟城多少」时，首重价会被当成全部 |
| **有 `lines` 时**，`fee` 照这批商品算好，已经算进免运费 | |
| `free_from` 是商品小计满多少免这种运费；没有这种优惠写 `null`。没有 `lines` 而 `fee` 是 `0.00` 的，一定写 `null` | 一直免运费，就没有门槛 |
| 天数从付款那天起算，日历天。不知道写 `null`，两个要么都有要么都 `null` | 工作天与日历天混着说，顾客会算错 |
| `pickup` 是能不能到店自取，与送不送得到无关 | |

`delivers`、`pickup`、`options` 都要写；`ref`、`name`、`fee`、`free_from` 与两个天数，每种送法都要写。

### 12.8 下单链接包（`1.3`）

`ordering.link` 必须收 `lines`：1～20 行，每行 `item`（商品的 `ref`）、`quantity`（1～9,999 的整数，超过的答 `INVALID_INPUT` 或 `too_many`）与可以不填的 `variant`（规格的 `ref`）。

```json
{ "link": "c_5f0c9b7e2a4d4c1f8e3b6a9d7c2e1f40",
  "url": "https://shop.example.com/cart?c=c_5f0c9b7e2a4d4c1f8e3b6a9d7c2e1f40",
  "expires_at": "2027-01-06T08:00:00Z", "pay_within_minutes": 15,
  "subtotal": {"amount": "25.80", "currency": "MYR"}, "problems": [] }
```

有一行不行，就整份不给链接：

```json
{ "link": null, "url": null, "expires_at": null, "pay_within_minutes": null, "subtotal": null,
  "problems": [ {"line": 2, "reason": "too_many", "available": 3} ] }
```

| 规则 | 为什么 |
| --- | --- |
| `problems` 空的，其余五项都要有（只有 `pay_within_minutes` 可以是 `null`）；不空的，五项都是 `null` | 不能一边说有问题，一边又给链接 |
| `line` 从 1 起，照送来的次序；一行只写一个问题 | |
| 同一款（同一个 `item`，不分规格）分成两行的，限购合起来算；同一个规格的，库存也合起来算 | 分开看都够，合起来不够 |
| `pay_within_minutes`：下单后几分钟没付就取消；没有这种限制写 `null` | 机器人给链接时要说清楚，否则顾客以为 7 天内慢慢付都行 |
| `reason`：`out_of_stock`、`too_many`（可以加 `available`：这一款**合起来**最多能买几个，1 起，比这次各行加起来要的少）、`unknown_item`、`variant_needed`、`wrong_variant`、`not_sold_here`（不能在网上买） | 顾客才知道要改哪一行 |
| `url` 是 `https`、500 字内；域名是接入时登记过的，一个字都不能差；不带账号密码与端口 | 错的链接会把顾客送到别处 |
| 网址里只有商品、数量与随机编号；没有价钱与顾客资料。`link` 守 `ref` 的规则，至少有 128 位随机 | 改了网址就能改价；猜得出就看得到别人的购物车 |
| 拿链接与打开链接都**不建订单、不留货**，可以打开很多次 | 聊天软件会先偷偷打开做预览 |
| 打开时重新算价钱、查库存；变了在页面上说明 | 过了一晚可能涨价或没货 |
| `subtotal` 只是商品小计，不含运费与整单优惠 | 机器人要说「以结账为准」 |
| `expires_at` 是 UTC，写成 `YYYY-MM-DDTHH:MM:SSZ`，从给出起最长 7 天 | 聊天这边只记 7 天，之后付款就对不上是哪段对话 |
| 烟、电子烟、处方药的商品一律答 `not_sold_here` | 旧订单里的编号可能绕过商品包的过滤 |

- **要与商品包在同一个接入**：编号都来自这段对话里商品包答过的，别的系统的编号不通用。没有合格而且验过的商品包，这个包打不开。
- 网址由程序做成按钮发给顾客。AI 只知道链接好了没有、小计、几时到期、多久内要付款与哪几行有问题，看不到网址。
- 这个角色的 `display` 与 `error.message` 聊天这边一律不用，只看 `data` 与错误代码；业务系统不要把网址写在那里。

### 12.9 登记、报价要求、报修（`1.4`）

三个包各有一个角色：`enquiry.submit`、`quotes.request`、`service.report`。都是低风险、不要身份，要做预览（§4.0）。

| 输入 | 要不要 | |
| --- | --- | --- |
| `topic` | 必须收 | 一句话说是什么事，100 字内 |
| `details` | 必须收 | 1,000 字内 |
| `area` | 可以没有 | 哪一区，100 字内 |
| `preferred_time` | 可以没有 | 顾客的原话，不是约好的时间，100 字内 |
| `reference` | 可以没有，只有 `service.report` | 车牌、订单或机器编号，50 字内 |

都是文字；「可以没有」的不能列为必填。`topic` 与 `details` 由 AI 写，里面可能有顾客自己说出来的资料。

**联系方式由顾客自己在窗口里填，AI 看不到。** 能力要写明问不问地址：

```json
{ "name": "crm_enquiry", "role": "enquiry.submit", "risk": "write_low", "requires_customer": false,
  "contact": {"address": "none"}, "…": "…" }
```

- `contact.address`：`none` 不问、`optional` 可填、`required` 必填。没写 `contact` 或写错，这个包不合格。担任别的角色、或没有角色的能力写了，忽略：拿不到联系方式。
- 这三个角色的 `input_schema` 里不能有 `contact`、`address`、`phone`、`email`、`contact_given`、`address_given`，有就是包不合格。
- `address` 改成比原来更常问的，Chatbot 当作变松，停下等运营者看；`contact` 一改，验收要重跑。

**预览**只说填了没有，不送内容：

```json
{ "contact_given": true, "address_given": true, "…": "…" }
```

没有的那一项不写。没有 `contact_given`，或 `required` 而没有 `address_given`，答 `INVALID_INPUT`。照 §4.0，预览不保存、也不记日志。`summary` 里不要写「已收到您的电话」之类的话。

**调用**才带内容：

```json
{ "contact": { "name": "陈美玲", "phone": "+60123456789", "email": null },
  "address": { "line1": "12, Jalan Bukit 5", "line2": null, "postcode": "68000", "city": "Ampang", "state": "MY-10", "country": "MY" }, "…": "…" }
```

- `phone` 与 `email` 至少一样，没填的是 `null`。`phone` 是 `+` 加国家码，只查过写法，没有查过是不是他的。`address` 没填就没有这一项；`line2`、`postcode` 可以是 `null`；邮编照顾客写的，没有核对。
- 同一个 `invocation_id` 再来，内容一样。
- **联系方式不是身份**：不能凭它查出或答出旧资料，也不能说「您已经是我们的客户」。
- 只能用来联系他谈这件事，不是同意收广告。

**答复**：`ok` 的 `data` 要有 `ref`（§12.4 的写法），给顾客日后问起用；里面不要有他的电话或电邮。`display` 可以写多久内联系；`display`、`summary`、`message` 里都不要写联系方式，Chatbot 不会替你遮掉，写了会留在它的办事记录里；写在预览的 `summary` 里的，AI 也看得到。

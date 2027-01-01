# 阶段 0 表结构（CHAT-006）

> 版本：0.1｜2026-12-06｜状态：**Kelvin 2026-12-06 批准**（PR #21）
>
> 依据：[DESIGN.md](DESIGN.md) §4（实例开关）、§5（租户模型）、§8.1（接手）、§9（对话记录）；问题答复 Q-03、Q-15、Q-16、Q-27。
> 本文把 §5.1 的实体落到列，供 CHAT-006 实现、设计预审核对。存号码（白名单、管理号码）与加密凭据，属个人数据设计闸门（`CLAUDE.md`）；本文即 006 的设计闸门。设计一变，批准作废。
>
> 2026-11-30～12-06 Kelvin 已定：①启动时核对实例记录从 006 挪到 007（006 合并即部署，而部署要到 007 才跑迁移）；②006 只建阶段 0 用得到的表。

---

## 1. 范围

**006 做**：引入 SQLAlchemy 与 Alembic；两版迁移——`0001` 基线接管现有三张审计表，`0002` 建实例记录与租户各表；与表一一对应的 SQLAlchemy 模型；迁移在真实 MySQL 上的测试（CI `integration`）。

**006 不做**：

| 不做的事 | 归哪个任务 |
| --- | --- |
| 应用启动时核对实例记录；镜像带上迁移文件；部署时先跑迁移 | CHAT-007（会话） |
| 凭据加解密、主密钥轮换（006 只建存密文的列，不写入任何行） | CHAT-008 |
| 号码格式校验、各项操作的业务规则与配置变更记录的写入 | CHAT-009 |
| 生成 Demo 租户、机器人改为从库里读 | CHAT-011 |
| 审计表加租户、渠道、顾客列，去掉 `audit.py` 的运行时建表 | CHAT-017 |
| 业务系统接入（`integration`）、计费关联（`billing_link`）、网页渠道的列 | 1b、2、3 阶段各自的迁移 |

---

## 2. 通用约定

- InnoDB，`utf8mb4` / `utf8mb4_unicode_ci`，与现有审计表一致。
- 主键 `id BIGINT UNSIGNED AUTO_INCREMENT`；人和命令行用的标识另设唯一列（如 `tenant.slug`）。
- 时间列 `DATETIME(3)`，写容器本地时间（`TZ=Asia/Kuala_Lumpur`），与审计表同一约定（`services/clock.py`）。
- **密文列**名以 `_enc` 结尾，`VARBINARY(2048)`，只放 CHAT-008 加密后的字节；仓库、日志、配置变更记录里都不出现明文。
- **号码**只存数字（国家码开头，不带 `+`、空格、横线），与 Meta 回调里的格式相同：`+60 12-345 6789` 存为 `60123456789`。格式化由 CHAT-009 的服务层做，库只存结果。
- 取值有限的列用 `VARCHAR` 加 `CHECK` 约束（MySQL 8.0.16 起强制执行）。
- 外键都建，`ON DELETE RESTRICT`：租户、App 不能在还有渠道、机器人时被删；停用走 `status`，不删行。

---

## 3. 表

### 3.1 `chatbot_instance`：实例记录（§4）

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `singleton` | `TINYINT` 主键，`CHECK (singleton = 1)` | 整张表只能有一行 |
| `env` | `VARCHAR(16)` 非空，`CHECK IN ('demo','production')` | 由迁移按执行迁移进程的 `CHATBOT_ENV` 写入，之后的迁移不改它 |
| `created_at` | `DATETIME(3)` 非空 | |

### 3.2 `tenant`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 主键 | |
| `slug` | `VARCHAR(32)` 非空，唯一 | 命令行用的标识，小写字母、数字、`-` |
| `name` | `VARCHAR(128)` 非空 | |
| `kind` | `VARCHAR(16)` 非空，`CHECK IN ('internal','customer','demo')` | 只影响计费模式与 Demo 校验（R-2.2）；`demo` 只能在 Demo 实例出现，由 009 校验 |
| `status` | `VARCHAR(16)` 非空，默认 `active`，`CHECK IN ('active','suspended','closed')` | |
| `default_handover` | `VARCHAR(16)` 非空，`CHECK IN ('phone_app','crm_inbox','workbench')` | 渠道没单独选时用它（Q-03）。迁移 0014 去掉了 `crm_inbox`，只剩 `phone_app`、`workbench`（CHAT-TASK-157，[DESIGN_CRM_LINK.md](DESIGN_CRM_LINK.md) 第 5 节） |
| `retention_months` | `SMALLINT UNSIGNED` 非空，默认 `12` | 对话与落盘数据的保留期（Q-16），CHAT-022 按它清理。不管网页聊天的对话内容，那些永久保存（[DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) K-3） |
| `created_at`、`updated_at` | `DATETIME(3)` 非空 | |

### 3.3 `meta_app`：Meta App（按实例共用）

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 主键 | |
| `app_id` | `VARCHAR(32)` 非空，唯一 | Meta 的 App 编号 |
| `name` | `VARCHAR(128)` 非空 | |
| `app_secret_enc` | `VARBINARY(2048)` 非空 | 回调验签用 |
| `verify_token_enc` | `VARBINARY(2048)` 非空 | 保存回调地址时 Meta 握手用 |
| `created_at`、`updated_at` | `DATETIME(3)` 非空 | |

### 3.4 `channel`：渠道（阶段 0 只有 WhatsApp）

> 迁移 0015（CHAT-TASK-161）加网页渠道：`meta_app_id`、`phone_number_id`、`waba_id`、`display_number`、`business_token_enc` 改成可空，新增五列，并按 `kind` 分开约束，见 [DESIGN_WEB_CHAT.md](DESIGN_WEB_CHAT.md) 4.1。下表是阶段 0 的样子。

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 主键 | |
| `tenant_id` | 外键 → `tenant.id`，非空 | |
| `kind` | `VARCHAR(16)` 非空，`CHECK (kind = 'whatsapp')` | 迁移 0015 放开为 `whatsapp`、`webchat`（CHAT-TASK-161） |
| `meta_app_id` | 外键 → `meta_app.id`，非空 | 验签用哪个 App 的 secret |
| `phone_number_id` | `VARCHAR(32)` 非空，**全实例唯一** | 入站路由键（§5.2、N-5） |
| `waba_id` | `VARCHAR(32)` 非空 | |
| `display_number` | `VARCHAR(20)` 非空 | 只存数字 |
| `business_token_enc` | `VARBINARY(2048)` 非空 | 发送、取媒体用 |
| `coexistence` | `BOOLEAN` 非空，默认 `false` | 为真时手机 App 回音一律让 AI 让位（Q-27） |
| `reply_scope` | `VARCHAR(16)` 非空，默认 `nobody`，`CHECK IN ('nobody','listed','everyone')` | AI 回复谁（R-6.2）；新渠道默认谁都不回 |
| `reply_numbers` | `JSON` 非空，默认 `(JSON_ARRAY())` | 数字字符串数组；只在 `listed` 时生效 |
| `admin_numbers` | `JSON` 非空，默认 `(JSON_ARRAY())` | 能发管理指令的同事号码；空 = 管理指令关闭 |
| `daily_limit` | `INT UNSIGNED` 非空，默认 `100` | 每个顾客号码每天最多处理几条（现状 `whatsapp_daily_msg_limit`） |
| `handover` | `VARCHAR(16)` 可空，取值同 `tenant.default_handover` | 空 = 用租户默认（Q-03）。迁移 0014 同样去掉了 `crm_inbox`；迁移 0015 给网页渠道加了 `whatsapp_link`，只用在渠道上（CHAT-TASK-161） |
| `verification` | `VARCHAR(64)` 可空 | 用哪个业务系统的哪项核验能力；阶段 0 没有业务系统，恒为空 = 不能用需要顾客身份的能力（§5.1）。2026-12-31 起 WhatsApp 认人改照 [DESIGN_WHATSAPP_IDENTITY.md](DESIGN_WHATSAPP_IDENTITY.md)，不用这一列 |
| `bot_selection` | `VARCHAR(16)` 非空，默认 `single`，`CHECK IN ('single','menu')` | `menu` 只给 Demo 号：顾客从该租户的机器人里选 |
| `bot_id` | 外键 → `bot.id`，可空 | `single` 时必填、`menu` 时为空，由 009 校验 |
| `status` | `VARCHAR(16)` 非空，默认 `active`，`CHECK IN ('active','disabled')` | |
| `created_at`、`updated_at` | `DATETIME(3)` 非空 | |

### 3.5 `bot`：机器人

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 主键 | |
| `tenant_id` | 外键 → `tenant.id`，非空 | |
| `bot_key` | `VARCHAR(32)` 非空；`(tenant_id, bot_key)` 唯一 | 如 `retail`，对应现有 `BotConfig.id` |
| `config` | `JSON` 非空 | 现有 `BotConfig` 的全部字段原样存一份（`bots/registry.py`），读出时用 `BotConfig` 校验；以后加的「可用能力」也放这里 |
| `status` | `VARCHAR(16)` 非空，默认 `active`，`CHECK IN ('active','disabled')` | |
| `created_at`、`updated_at` | `DATETIME(3)` 非空 | |

### 3.6 `config_change`：配置变更记录（R-3.5）

名字不叫 `audit_log`，免得和对话审计的三张表混淆。

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 主键 | |
| `tenant_id` | 外键 → `tenant.id`，可空 | 改 Meta App 这类不属于某个租户的操作为空 |
| `actor` | `VARCHAR(64)` 非空 | 谁做的：运营命令必填的操作人 |
| `action` | `VARCHAR(64)` 非空 | 如 `channel.set_reply_scope` |
| `target_type`、`target_id` | `VARCHAR(32)`、`BIGINT UNSIGNED` 非空 | 改的是哪张表的哪一行 |
| `changes` | `JSON` 非空 | `{"列名": {"from": …, "to": …}}`；密文列只记 `"changed"`，不记值 |
| `created_at` | `DATETIME(3)` 非空 | |

只增不改：服务层只插入，没有更新、删除的代码路径。记录里会有号码（如加进白名单的号码），保留期跟随租户（Q-16）；按期删除由 CHAT-TASK-137 加进每日清理。`tenant_id` 为空的行（Meta App 的改动、重新加密，里面没有号码）不按保留期删（Kelvin 2026-12-24 定）。

---

## 4. 迁移

### 4.1 规则

1. **迁移进程必须设 `CHATBOT_ENV`**，取值 `demo` 或 `production`；没设或取值不对，一版都不跑、不改库（`migrations/env.py` 在执行任何迁移之前检查）。
2. **迁移前核对**：库里已有 `chatbot_instance` 时，它的 `env` 与 `CHATBOT_ENV` 不同就拒绝、不改库。部署配错连接串、连到另一种实例的库时，迁移不会跑。
3. **`0001` 基线**：三张审计表 `CREATE TABLE IF NOT EXISTS`，结构逐字照 `services/audit.py` 当前的 `SCHEMA`（迁移里写一份冻结的副本，不 import 应用代码）。已存在的表、表里的行都不动。降级不删任何表：表可能早于 Alembic 就存在。
4. **`0002` 租户**：建 §3 的六张表，并按 `CHATBOT_ENV` 写入 `chatbot_instance` 的唯一一行。降级删这六张表，只用于 CI 与开发库。
5. 版本号记在 Alembic 默认的 `alembic_version` 表里，与实例的其他表同一个库（Demo：`ai_chatbot`）。

### 4.2 例子

| # | 迁移前 | 操作 | 迁移后 |
| --- | --- | --- | --- |
| 1 | Demo 现在的库：三张审计表各有数据，没有 `alembic_version` | `CHATBOT_ENV=demo` 升到最新 | 审计行一行不变；`alembic_version` = `0002`；`chatbot_instance` 一行 `demo`；其余五张新表为空 |
| 2 | 空库 | `CHATBOT_ENV=production` 升到最新 | 三张审计表与 `audit.py` 运行时建出来的结构相同；`chatbot_instance` 一行 `production` |
| 3 | 例 1 迁完的库 | `CHATBOT_ENV=production` 升到最新 | 拒绝，库不变，错误写明库是 `demo`、进程是 `production` |
| 4 | 例 1 迁完的库 | 不设 `CHATBOT_ENV` 升到最新 | 拒绝，库不变，错误写明要设的变量 |
| 5 | 例 1 迁完的库 | 再升一次 | 什么都不改（已是最新） |
| 6 | 例 2 迁完的库 | 降到底，再升到最新 | 六张新表先删后重建；三张审计表一直在；最后与例 2 相同 |
| 7 | 已有渠道 `phone_number_id = 111` | 再插一条 `phone_number_id = 111` 的渠道（可以属于别的租户） | 唯一约束拒绝 |
| 8 | 渠道 `reply_scope = nobody`、`reply_numbers = ["60123456789"]` | 该号码来消息 | 不回（只有 `listed` 时名单才生效）。这条由 CHAT-019 实现，这里只说明列的含义 |

006 的测试至少覆盖例 1～7（例 1、2、6 比对表结构用 `SHOW CREATE TABLE`），全部标 `integration`、在真实 MySQL 上跑。

---

## 5. 与 DESIGN §5.1 的差异

| §5.1 | 本文 | 理由 |
| --- | --- | --- |
| `tenant ─ meta_app_link ─ meta_app` | 不建 `meta_app_link`；`channel.meta_app_id` 指向 App | 阶段 0 每个实例一个 App，租户用哪个 App 由它的渠道决定；以后真要按租户授权 App，再加表 |
| `handover_config`（默认接手方式、工作台账号） | 默认接手方式放进 `tenant.default_handover`，不建表 | 阶段 0 只有这一个值；工作台账号在阶段 2 另有设计 |
| `audit_log` | 改名 `config_change` | 避免和对话审计表混淆 |
| `integration`、`billing_link`、网页渠道的列 | 不建 | Kelvin 2026-12-06 定：006 只建阶段 0 用得到的 |

§5.1 以外新增 `tenant.retention_months`：Q-16 定了按租户配置保留期，CHAT-022（阶段 0）要用。

---

## 6. 其他任务要跟着改的地方

- **CHAT-007**：Dockerfile 拷贝 `alembic.ini` 与 `migrations/`（现在只拷贝 `app/`）；部署时先 `alembic upgrade head`，失败不切容器；应用启动时按 §4.1 第 2 条的同一个函数核对实例记录（表或行不存在、读不到、不一致都拒绝启动）。007 合并后，Demo 的 `MYSQL_URL` 从可选变为必填。
- **DESIGN.md §13** 的 CHAT-006 一行（路径与验收）按本文改；本文批准后与 006 的登记一起改。

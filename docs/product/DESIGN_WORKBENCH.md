# 自带工作台与对话分配：设计

> 版本：0.1｜2026-12-07｜状态：**草案，待 Kelvin 批准**。
>
> 需求：[REQUIREMENTS_ASSIGNMENT.md](REQUIREMENTS_ASSIGNMENT.md) 0.4（R-9.1～R-9.32，Kelvin 2026-12-07 批准）与 [REQUIREMENTS.md](REQUIREMENTS.md) R-4.5、R-1.3、R-2.3、N-4。本文同时是 [DESIGN.md](DESIGN.md) §8.4 末尾说要补的「工作台账号与登录短设计」。
>
> 本文存同事的用户名、密码摘要、登录记录、提醒号码与「谁接了哪段对话」的记录，属个人数据设计闸门（`CLAUDE.md`）：批准后才登记任务、写代码；设计一变，改动部分的批准作废。
>
> Kelvin 2026-12-07 已定：主管提醒除页面内提醒外，发 WhatsApp 模板消息（第 10 节）。
>
> 文中「现状」指 2026-12-07 `master`（`48bd150`）。阶段 0 只做完 CHAT-006；本文依赖的阶段 0 任务见第 1.3 节。

---

## 1. 范围

### 1.1 做

- 工作台的同事账号、登录、会话（第 4 节）。
- 工作台的基本操作：看对话、接手、回复、交还（R-4.5）。
- 对话分配：开关、组与类别、自动分配、手动操作、上线与离开、超时收回、排队、提醒、记录（R-9.x）。
- 表结构（第 5 节）、规则怎么落（第 6、7 节）、接口（第 8 节）、运营命令（第 9 节）、任务拆分草案（第 14 节）。

### 1.2 不做

需求第 6 节列的全部照旧不做。本文另外不做：

| 不做 | 说明 |
| --- | --- |
| 网页注册、找回密码、邮件或短信验证、双重验证 | 沿用 Stock Core 后台登录的范围 |
| 按渠道限制同事能看哪些对话 | 一个租户的账号能看该租户全部渠道（D-9） |
| 话术、提醒模板由租户自己改 | 首期写在代码里与由 Acuven 人员登记（第 10、11 节） |
| 分配规则的历史版本、撤销 | 只留改动记录（R-9.31） |
| 工作台里发图片、文件、语音 | 首期只发文本与已登记的模板（DESIGN §8.4） |

### 1.3 依赖

本文的任务排在阶段 2，开工前这些要已经合并：

| 依赖 | 用它的什么 |
| --- | --- |
| CHAT-009、010 | 租户服务层与运营命令的骨架，本文的命令加在里面 |
| CHAT-012、013 | 按渠道凭据发送 |
| CHAT-017 | 对话表带 `tenant_id`、`channel_id`、`customer_ref` |
| CHAT-018～021 | 管理指令、统一接手状态机与通道接口；本文是第三个通道 |

---

## 2. 设计决定

本文自己定的事都列在这里，批准本文即同意「决定」一栏；不同意的指出编号。标 ★ 的六条改动了已批准的内容或有明显代价，表后单独说明。

| # | 决定 | 另一种做法 |
| --- | --- | --- |
| D-1 ★ | 接手状态放进 MySQL 的 `conversation` 表，一段对话一行；分配是这一行上的列。CHAT-020 登记时就把状态落在这张表，不再放 Redis 的顾客档案里 | 020 仍放 Redis，阶段 2 第一个任务再搬到 MySQL |
| D-2 | 登录照 Stock Core 后台登录（`ADMIN_AUTH.md` 0.3）：标准库 scrypt、服务端会话、cookie、由会话导出的防跨站令牌、失败不可区分、按来源与用户名锁定。取值不变，差异见第 4.2 节 | 照 CRM Demo 的 JWT 做法（没有经过批准的设计，且会暴露账号是否存在） |
| D-3 | 用户名在租户内唯一；登录时填租户代号、用户名、密码三项，页面记住租户代号 | 用户名全实例唯一（Core 的做法），不填租户代号 |
| D-4 ★ | 账号只存用户名，不存姓名、邮箱；建议起不含真实姓名的短名。同事之间看到的就是用户名 | 另存一个显示名 |
| D-5 ★ | Acuven 人员开通账号时设的是临时密码，同事首次登录必须改；同事可以在工作台里改自己的密码 | 照 Core：只能由 Acuven 人员重设 |
| D-6 | 状态只在四种时候变（第 6.2 节），自动分配、认领、转出、收回、进出队列都不改状态的取值 | 进队列时把状态改回 `requested` |
| D-7 | 不设「一轮」的表；一轮的各项记在 `conversation` 行上，用 `round_no` 把分配记录归到轮 | 另建一张轮的表 |
| D-8 | 凡是改分配的操作，都在一个事务里先锁该租户的分配设置行，再锁对话行；所以同一租户的分配操作排队执行 | 只锁对话行（上限与轮流在并发下会算错） |
| D-9 | 一个租户的启用账号能看该租户全部渠道的对话；只有接手方式是工作台的渠道能接手、回复、交还 | 按渠道给账号授权 |
| D-10 | 计时靠应用里一个每 5 秒跑一次的后台循环，到期的事在循环里做；所以实际时间最多比设定晚约 5 秒 | 每个计时单独排定时器（重启即丢） |
| D-11 | 页面每 3 秒向服务端问一次变化（满足 R-9.18 的 5 秒）；这次请求同时当作「页面还开着」的信号 | 服务端推送（现有导演台的做法，只能单进程） |
| D-12 | 判断类别是一次单独的模型调用，只给它类别的名称、说明与最近 6 条顾客消息，输出只能是某个类别或「判断不了」；调用失败按判断不了处理 | 让机器人在转人工工具里顺带填类别 |
| D-13 | 类别选单用 WhatsApp 的列表消息；所以一个租户最多 10 个类别 | 纯文字编号（不限数量，但顾客容易回错） |
| D-14 | 四个可改的数有上下限：选单等待 30 秒～10 分钟；无操作离开 5～120 分钟；超时收回 1～60 分钟；上限 1～50 段 | 不设限 |
| D-15 ★ | 发给主管的 WhatsApp 提醒，同一位主管 5 分钟内最多一条；被压掉的在页面内提醒里照样有 | 每次都发 |
| D-16 | 提醒模板的参数只有组名与条数，不带顾客的名字、号码、对话内容 | 带上顾客信息方便主管判断 |
| D-17 | 第一次给租户的渠道打开分配时，租户还没有默认组，就自动建一个空的「默认组」 | 没有默认组就拒绝打开 |
| D-18 | 同事回复要带幂等键，同一个键重复提交只发一次 | 不带，靠前端防重复点击 |
| D-19 ★ | 顾客看到的四句话写在第 11 节，中、英、马来三种，首期写在代码里 | 每个租户自己配 |
| D-20 ★ | Demo 实例每晚重置时，演示租户的进行中各轮全部结束、分配记录与提醒清空、同事都改成离开；账号、组、类别、规则保留 | 分配数据不重置 |
| D-21 | 预付费租户被停用、不能调模型时（Q-26）：不判断类别，有类别就直接发选单，顾客说了别的话进默认组；排队中机器人不回答 | 停用期间关闭分配 |
| D-22 | 登录记录保留 90 天，过期与已撤销的会话保留 30 天，已读提醒保留 30 天，由一个每天跑一次的清理任务删除 | 只写计划，不做清理（Core 目前的状态） |

标 ★ 的六条：

- **D-1**：这是对阶段 0 计划的改动。现状是接手标记放在 Redis 的顾客档案里；DESIGN §8.1 写的是「合成一份，放在对话记录上」，但 CHAT-020 的草案路径里没有迁移。分配需要「两人同时认领只有一个成功」「某位同事手上有几段」「哪些到时间了」，这些在 MySQL 里用行锁与查询就能做对，放 Redis 要自己拼。如果 020 先按 Redis 做，阶段 2 要把线上正在用的状态搬一次。所以建议 020 登记时就加一版迁移建 `conversation` 表的状态列（第 5.8 节上半）。代价：020 多一版迁移，每条入站消息多读一次库（现在已经每条写库）。
- **D-4**：同事的用户名会被同租户的其他同事看到，也写进分配记录。只存用户名是照 Core 的做法把个人数据压到最少。代价：租户想显示「陈小姐」这样的称呼时，只能把它起进用户名。
- **D-5**：与 Core 不同。Core 的账号是 Acuven 自己的运维人员；这里是客户的员工，如果密码一直是 Acuven 人员设的那个，Acuven 人员就能以客户员工的身份登录、看客户的聊天，与 hub 的 B-06（平台人员默认不能看外部客户的聊天）相抵。所以临时密码只能用来改密码。代价：多一个改密码的接口与页面。
- **D-15**：例 8 那种一次分到 5 段、都没回的情况，会连着收回 5 次。不限的话主管手机连响 5 次，Meta 也按条收费。
- **D-19**：这几句是顾客会看到的，批准本文即批准这几句。排队时明说「同事现在不在线」，与现有话术「请稍等一下」不同；现有 Demo 的设计原则是不让顾客看到交接，但排队时机器人还在继续回答，不说明反而会让顾客以为同事在回。
- **D-20**：重置后，潜在客户第二天打开工作台看到的是空队列。演示用的账号与组不用每天重建。

---

## 3. 个人数据

| 数据 | 存在哪 | 谁能看到 | 保留 |
| --- | --- | --- | --- |
| 同事用户名、角色 | `workbench_account` | 同租户的同事；Acuven 运营人员 | 账号停用后行保留（记录里还指着它）；租户停用后 30 天内随对话删除（N-4） |
| 密码 | 只存 scrypt 摘要 | 没有人 | 同上 |
| 主管的提醒号码 | `workbench_account.notify_number` | Acuven 运营人员；不在工作台里显示 | 同上；取消时由运营命令清空 |
| 登录记录 | `workbench_login_attempt`：时间、结果、来源地址与用户名的摘要（不存原文） | Acuven 运营人员 | 90 天（D-22） |
| 会话 | `workbench_session`：令牌的摘要、起止时间 | 没有人 | 到期或撤销后 30 天 |
| 上线状态、无操作到期时刻、页面最近来问的时间 | `workbench_account` 上的当前值，不留历史 | 上线状态同租户同事可见；后两项不显示 | 只有当前值 |
| 谁在什么时候接、转、被收回了哪段对话 | `assignment_event` | 同租户的同事（在对话里看） | 与对话记录相同（租户的 `retention_months`，R-9.30） |
| 提醒 | `workbench_notice` | 收到提醒的那位同事 | 已读后 30 天；未读的随对话保留期 |
| 设置改动 | 现有 `config_change` | Acuven 运营人员 | 跟随租户（SCHEMA_PHASE0 §3.6） |

- 顾客看不到任何一项，包括是哪一位同事在回（需求第 6 节）。
- 密码、会话令牌、防跨站令牌的原文不进日志、异常信息、命令输出；数据库引擎开 `hide_parameters`。
- 发给模型的只多一样：判断类别时的最近 6 条顾客消息（D-12），与机器人平时回答用的是同一个模型供应商，范围不超出现有的。
- 发给 Meta 的只多一样：给主管提醒号码发的模板消息（第 10 节）。主管的号码登记前要本人同意接收，由开通的 Acuven 人员在命令的 `--reason` 里写明。
- `assignment_event` 带时间，算得出同事的响应快慢；本文不建任何统计表、接口、页面（R-9.28）。
- Acuven 人员不因为是平台方就有工作台账号。要进某个客户租户的工作台，得在那个租户下开一个账号，命令要填操作人与原因，留在 `config_change` 里（B-06）。

---

## 4. 账号、登录、会话

### 4.1 与 Stock Core 相同的

取值照 `acuven_stock_core/docs/ADMIN_AUTH.md` 0.3（Kelvin 2026-11-23 批准，已实现），实现时对着那份文档与它的代码写，不重新发明：

- 用户名：转小写后匹配 `[a-z0-9][a-z0-9._-]{2,31}`。
- 密码：12～128 个字符，不做组成规则，转小写后不能等于用户名。
- 摘要：`hashlib.scrypt`，N=2^14、r=8、p=5，16 字节随机盐，64 字节摘要；存成带参数的一个字符串；用户名不存在时照样算一次假摘要。
- 会话：登录成功发一个随机令牌，库里只存它的 SHA-256；自登录起 12 小时到期，使用中不延长；退出、重设密码、停用账号时撤销。
- cookie：`HttpOnly`、`Secure`、`SameSite=Strict`、`Path=/`，不设 `Domain`，名字带 `__Host-` 前缀。
- 防跨站：令牌由会话令牌算出、不入库，前端放在请求头里；所有改数据的接口都要带。登录接口拒绝跨站请求、只收 JSON、请求体不超过 4096 字节、校验失败回固定的错误（不回显密码）。
- 三种失败（用户名不存在、密码错、账号停用）对外是同一个 401。
- 锁定：60 分钟滑动窗口；同一来源加同一用户名失败满 10 次、或同一来源失败满 30 次即锁定，回 429；到时自动解除，没有人工解锁。记录存库表。
- 同时最多两个摘要计算，进行中的登录满 10 个回 503。
- 来源地址只取边缘代理写入的那个请求头。

### 4.2 与 Stock Core 不同的

| 项 | Core | 本文 | 理由 |
| --- | --- | --- | --- |
| 用户名唯一范围 | 全库 | 租户内；登录多填一项租户代号（`tenant.slug`） | 多个客户各自起名，不应互相占用（D-3） |
| 锁定用的键 | 来源＋用户名 | 来源＋租户代号＋用户名 | 随上一项 |
| 角色 | 只有管理员 | `agent`（同事）、`supervisor`（主管） | R-9.3 |
| 改密码 | 只有运营命令 | 运营命令设临时密码，首次登录必须改；同事可改自己的密码（要填当前密码，改后撤销该账号其余会话） | D-5 |
| 表与主键 | `adm_` 加 ULID，UTC 时间 | 自增 `BIGINT`，容器本地时间 `DATETIME(3)` | 照本仓库 SCHEMA_PHASE0 §2 的约定 |
| 登录记录的清理 | 计划 90 天，未实现 | 本文的任务里做（D-22） | |
| 实例 | 只在生产实例 | 两个实例都有，由配置项 `WORKBENCH_ENABLED` 打开，默认关 | DESIGN §4：工作台两个实例都有；Demo 上给潜在客户看 |

- 被标为「必须改密码」的会话只能查看自己的会话、改密码、退出，其它接口回 403。
- 租户 `status` 为 `closed` 时不能登录；`suspended`（欠费停用）时可以登录，因为这时顾客的消息要靠人来回（Q-26）。
- **上线前提**：来源地址要对。现状是边缘 nginx 已写入来源地址，但本仓库前端容器的 nginx 在 `/api/` 上又用自己看到的对端地址覆盖了一次，后端看到的全是同一个地址——照现在的配置，任何人一小时内输错 30 次就能把所有同事锁 60 分钟。工作台的接口要单独一段转发规则，把边缘写的那个头原样传下去；域名若经过 CDN 代理，边缘还要先还原真实来源。这一项写进部署任务的验收（第 14 节 W-15），上线前实测。

### 4.3 运营命令（账号）

容器里执行，加在 CHAT-010 的命令行里；每条都要 `--tenant`、`--actor`（操作人）、`--reason`，成功后写一条 `config_change`（不写密码与摘要）：

| 命令 | 做什么 |
| --- | --- |
| `workbench-account create` | 开账号：用户名、角色；临时密码交互输入两次，不接受命令行参数或环境变量；新账号是离开状态、必须改密码 |
| `workbench-account reset-password` | 重设为临时密码，撤销全部会话，标为必须改密码 |
| `workbench-account disable` / `enable` | 停用、启用。停用时撤销全部会话，并按 R-9.25 收回他名下的对话 |
| `workbench-account set-role` | 改成同事或主管 |
| `workbench-account set-notify-number` | 登记或清空主管的提醒号码（只对主管） |

R-9.5 的两条（最后一位主管不能停用、不能降级）在服务层里校验，命令与将来的自助后台走同一处。

---

## 5. 表

通用约定照 [SCHEMA_PHASE0.md](SCHEMA_PHASE0.md) §2（InnoDB、`utf8mb4`、主键自增 `BIGINT UNSIGNED`、时间 `DATETIME(3)` 容器本地时间、取值有限的列用 `CHECK`、外键 `ON DELETE RESTRICT`、号码只存数字）。除 5.8、5.11 外都是新表，放在新的迁移里；已有的迁移 0001、0002 不改。

### 5.1 `workbench_account`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 主键 | |
| `tenant_id` | 外键 → `tenant.id`，非空 | |
| `username` | `VARCHAR(32)` 非空；`(tenant_id, username)` 唯一 | 规则见 4.1 |
| `password_hash` | `VARCHAR(255)` 非空 | |
| `must_change_password` | `BOOLEAN` 非空，默认 `true` | D-5 |
| `role` | `VARCHAR(16)` 非空，`CHECK IN ('agent','supervisor')` | |
| `notify_number` | `VARCHAR(20)` 可空 | 主管的提醒号码，只存数字 |
| `presence` | `VARCHAR(8)` 非空，默认 `away`，`CHECK IN ('online','away')` | R-9.24 |
| `idle_due_at` | `DATETIME(3)` 可空 | 到这个时刻还没有新的「操作」就改成离开；每次操作与每次上线时写成 现在 + 当时的无操作离开时间（R-9.24） |
| `last_seen_at` | `DATETIME(3)` 可空 | 最近一次页面来问变化（D-11），最多每 20 秒写一次 |
| `last_auto_assigned_at` | `DATETIME(3)` 可空 | 最近一次被自动分到（R-9.21），空 = 从没分到过 |
| `created_at`、`password_updated_at` | `DATETIME(3)` 非空 | |
| `disabled_at` | `DATETIME(3)` 可空 | 非空即停用；不删行 |

### 5.2 `workbench_session`

`id`；`tenant_id`、`account_id`（外键）；`token_hash CHAR(64)` 全表唯一；`created_at`、`expires_at`（`CHECK expires_at > created_at`）；`revoked_at` 可空。

### 5.3 `workbench_login_attempt`

`id`；`occurred_at`；`throttle_key CHAR(64)`、`source_key CHAR(64)`（各与 `occurred_at` 建复合索引）；`tenant_id`、`account_id` 可空（认不出时为空）；`outcome`（`CHECK IN ('success','bad_password','unknown_user','disabled','locked')`）。只增不改。

### 5.4 `assignment_settings`：每个租户一行

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `tenant_id` | 主键，外键 → `tenant.id` | 这一行也是该租户分配操作的锁（D-8） |
| `strategy` | `VARCHAR(16)` 非空，默认 `round_robin`，`CHECK IN ('round_robin','least_busy')` | 基础分法（R-9.21） |
| `default_group_id` | 外键 → `agent_group.id`，可空 | 有渠道开着分配时由服务层保证非空 |
| `menu_wait_seconds` | `SMALLINT UNSIGNED` 非空，默认 `120` | 上下限见 D-14 |
| `idle_away_seconds` | `SMALLINT UNSIGNED` 非空，默认 `900` | |
| `reply_timeout_seconds` | `SMALLINT UNSIGNED` 非空，默认 `300` | |
| `max_auto_assigned` | `SMALLINT UNSIGNED` 非空，默认 `5` | |
| `updated_at` | `DATETIME(3)` 非空 | |

开通第一个账号时建这一行。

### 5.5 `agent_group`、`agent_group_member`

- `agent_group`：`id`；`tenant_id`；`name VARCHAR(64)`；`created_at`；`deleted_at` 可空。删除是标记删除，分配记录里还看得到名字；未删除的组在租户内不重名（由服务层在锁内校验）。
- `agent_group_member`：`group_id`、`account_id` 联合主键；`created_at`。组与账号必须同租户，由服务层校验。

### 5.6 `conversation_category`

`id`；`tenant_id`；`name VARCHAR(64)`（选单里显示）；`description VARCHAR(255)`（给模型看的一句说明，可空）；`group_id` 外键 → `agent_group.id`；`position SMALLINT`（选单里的顺序）；`deleted_at` 可空。一个租户未删除的类别最多 10 个（D-13）。

### 5.7 `channel` 加一列

`assignment_enabled BOOLEAN` 非空，默认 `false`（R-9.1）。

### 5.8 `conversation`：一段对话一行

「一段对话」= 一个渠道上的一个顾客身份（R-9.17）。审计表里已有的 `conversation_id` 是另一回事（一次演示或一次重新开始算一段），两者靠 `channel_id` 加 `customer_ref` 对上。

上半是接手状态（DESIGN §8.1 的字段，建议由 CHAT-020 建，D-1）：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 主键 | |
| `tenant_id`、`channel_id` | 外键，非空 | |
| `customer_ref` | `VARCHAR(64)` 非空；`(channel_id, customer_ref)` 唯一 | 号码或 BSUID，与 CHAT-017 的同名列同义 |
| `state` | `VARCHAR(16)` 非空，默认 `ai`，`CHECK IN ('ai','requested','human')` | 唯一的一份接手状态（R-4.6、R-9.12） |
| `via` | `VARCHAR(16)` 可空 | 这一轮由谁引起（DESIGN §8.1 的取值） |
| `since` | `DATETIME(3)` 可空 | 这一轮开始的时间；队列按它排（R-9.23） |
| `last_human_at`、`expires_at` | `DATETIME(3)` 可空 | 空闲 24 小时回到 AI 的计时 |
| `hold` | `BOOLEAN` 非空，默认 `false` | 管理指令 `#hold` |
| `round_no` | `INT UNSIGNED` 非空，默认 `0` | 每开始一轮加一 |
| `updated_at` | `DATETIME(3)` 非空 | 页面按它取变化（D-11） |

下半是分配（本文加，新的迁移），只在开了分配的渠道上有值：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `round_origin` | `VARCHAR(8)` 可空，`CHECK IN ('customer','staff')` | 这一轮的起因（R-9.15）。有一轮在进行而它为空 = 这一轮不按分配处理（开关打开之前开始的，R-9.32） |
| `group_id` | 外键 → `agent_group.id`，可空 | 对话的组（R-9.14） |
| `menu_due_at` | `DATETIME(3)` 可空 | 非空 = 在等顾客回类别选单；值是到时进默认组的时刻（发出时刻 + 当时的选单等待时间） |
| `queued_at` | `DATETIME(3)` 可空 | 非空 = 在队列里；值是最近一次进队列的时间（R-9.27） |
| `assignee_id` | 外键 → `workbench_account.id`，可空 | 非空 = 已分配给他 |
| `assigned_at` | `DATETIME(3)` 可空 | 分到他的时刻 |
| `reply_due_at` | `DATETIME(3)` 可空 | 非空 = 在等他或主管的第一次回复；值是超时收回的时刻（分到时刻 + 当时的超时时间，R-9.26）。有人回复后清空；这一轮有了手机回复或 `#hold` 也清空（R-9.29） |
| `told_at` | `DATETIME(3)` 可空 | 这一轮已经告诉过顾客转给同事（R-9.10） |
| `phone_touched` | `BOOLEAN` 非空，默认 `false` | 这一轮里有过手机回复或 `#hold`（R-9.29） |
| `round_last_replier_id` | 外键 → `workbench_account.id`，可空 | 这一轮里最后回复的同事 |
| `last_agent_id` | 外键 → `workbench_account.id`，可空 | 上一位同事（R-9.17），跨轮保留 |

库里强制的约束：

- `menu_due_at`、`queued_at`、`assignee_id` 三者最多一个非空。
- `reply_due_at` 非空时 `assignee_id` 非空。
- `state = 'ai'` 时，下半除 `last_agent_id` 外全为空或 `false`。
- `phone_touched` 为真时 `queued_at` 为空。

索引：`(tenant_id, assignee_id)`（数手上的对话）、`(tenant_id, queued_at)`、`(tenant_id, updated_at)`。

「手上的对话数」= 该租户里 `assignee_id` 是他的行数。一轮结束即清空 `assignee_id`，所以不用另外记数。

### 5.9 `assignment_event`：分配记录（R-9.30）

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | 主键 | |
| `tenant_id`、`conversation_id` | 外键，非空 | |
| `round_no` | `INT UNSIGNED` 非空 | |
| `kind` | `VARCHAR(16)` 非空，`CHECK IN ('round_started','menu_sent','group_set','assigned','queued','transferred','reclaimed','unassigned','phone_reply','origin_changed','round_ended')` | |
| `from_account_id`、`to_account_id` | 外键，可空 | 从谁到谁 |
| `from_group_id`、`to_group_id` | 外键，可空 | |
| `actor_kind` | `VARCHAR(16)` 非空，`CHECK IN ('agent','supervisor','auto','timeout','admin_number','system')` | 谁操作的 |
| `actor_account_id` | 外键，可空 | 操作者是同事或主管时 |
| `reason` | `VARCHAR(32)` 可空 | 如 `category`、`menu_choice`、`menu_timeout`、`default_group`、`last_agent`、`round_robin`、`least_busy`、`claim`、`takeover`、`handback`、`idle_expired`、`queue_expired`、`account_disabled`、`switch_off`、`group_deleted`、`bot_command`、`menu_keyword`、`demo_reset` |
| `category_id` | 外键，可空 | 判断出或选中的类别 |
| `created_at` | `DATETIME(3)` 非空 | |

只增不改。「这一轮里谁被收回过、谁自己转出过」（R-9.20 第四点）从本表按 `conversation_id`、`round_no` 查：`kind = 'reclaimed'` 的 `from_account_id`，以及 `kind = 'transferred'` 且 `actor_account_id = from_account_id` 的。主管把对话从乙指定给甲，不算乙转出过（例 9）。

### 5.10 `workbench_notice`：页面内提醒（R-9.28）

`id`；`tenant_id`；`account_id`（收的人）；`kind`（`CHECK IN ('queue_waiting','reply_timeout','reclaimed_from_you')`）；`conversation_id`、`group_id` 可空；`created_at`；`read_at` 可空；`whatsapp_sent_at` 可空（发过 WhatsApp 才有）。

### 5.11 `chat_messages` 加一列，`channel_template` 新表

- `chat_messages.agent_account_id`：外键，可空。工作台发出的回复写发送人；页面据此显示是哪位同事回的，「手机回复」的标记沿用 CHAT-020 回音通道记下的来源。
- `channel_template`：`id`；`channel_id`；`purpose`（`CHECK IN ('agent_reply','queue_reminder','timeout_reminder')`）；`name`、`language`；`slot_count`；`status`。由 Acuven 人员登记已在 Meta 过审的模板；`agent_reply` 是 24 小时窗口外同事能发的（DESIGN §8.4），后两种是主管提醒（第 10 节）。

---

## 6. 状态与分配

### 6.1 一行表示什么

开了分配的渠道上，一段对话任何时刻恰好是下面五种之一，由 5.8 的列读出：

| 情况 | 判法 | AI 回答吗（R-9.9） |
| --- | --- | --- |
| 没有一轮在进行 | `state = 'ai'` | 回答 |
| 等类别选单 | `menu_due_at` 非空 | 这条消息用来定组；定组后进了队列就回答，分到了同事就不回答 |
| 在队列里 | `queued_at` 非空 | 回答 |
| 已分配 | `assignee_id` 非空 | 不回答 |
| 搁着 | 一轮在进行，以上三项都空 | 不回答 |

- 「搁着」只有三种来历：手机回复或 `#hold` 过且没有分给谁（R-9.29）；开关打开之前就开始的一轮（`round_origin` 为空，照 R-4.4）；渠道关掉分配之后（R-9.32）。
- 没开分配的渠道只看 `state`：`ai` 回答，其余不回答（R-4.4，现状不变）。

### 6.2 状态什么时候变（D-6）

| 时候 | `state` |
| --- | --- |
| 顾客要人工；或主管把 AI 正在答的对话转给某个组 | `ai` → `requested` |
| 同事或主管回复；手机回音；`#hold`；同事主动接手、主管指定了一段 AI 正在答的对话 | → `human` |
| 一轮结束 | → `ai` |
| 其余（自动分配、认领但还没回、转给同事、转给组、超时收回、进出队列、开关切换） | 不变 |

所以一段有同事回过、后来被转给组而排队的对话，`state` 是 `human`、同时在队列里、AI 在回答。AI 回不回答只按 6.1，不按 `state`。

### 6.3 各个操作

下表每一行是一个事务：先锁租户的 `assignment_settings` 行，再锁对话行，核对「前提」，不满足就什么都不改并报错（接口回 409，带上当前归谁）。每一行都至少写一条 `assignment_event`，并更新 `updated_at`。凡是清 `assignee_id` 的地方，`assigned_at`、`reply_due_at` 一并清。

事务里不调模型、不发消息：判断类别的模型调用在事务之前做，拿到结果后再开事务、重新核对前提（这期间对话被人认领了，结果就作废）；发给顾客的话与同事的回复在事务提交之后才发。同事的回复先在事务里记下归属与这条待发的消息，提交后发送；发送失败时归属不退回，接口如实报发送失败。

| 操作 | 前提 | 做什么 |
| --- | --- | --- |
| 开始一轮（顾客要人工） | 没有一轮在进行 | `state = requested`，`round_no` 加一，`round_origin = customer`；接着「定组」 |
| 定组 | 这一轮是顾客要的，还没有组 | 按 7.1 判断：得出类别 → `group_id`、告诉顾客（第 11 节）、接着「选人」；判断不了且租户有类别 → 发选单，写 `menu_due_at`；租户没有类别 → 默认组，同前 |
| 选单应答、选单到时 | `menu_due_at` 非空 | 按 7.1 得出组（到时 = 默认组），清 `menu_due_at`，告诉顾客，接着「选人」 |
| 选人 | 顾客要的一轮，`phone_touched` 为假，没有分给谁 | 按 7.2 选：选到 → `assignee_id`、`assigned_at`、`reply_due_at`，清 `queued_at`，更新那位同事的 `last_auto_assigned_at`；没选到 → 不在队列的进队列（`queued_at` = 现在），已在队列的不动 |
| 认领、主动接手 | 没有分给谁 | 没有一轮在进行时先开始一轮：`round_origin = staff`、`state = human`。`assignee_id` = 自己，`assigned_at`、`reply_due_at`（点按钮认领的要等他回；直接回复而认领的随下一行清掉），清 `menu_due_at`、`queued_at` |
| 回复 | 分给了自己；或自己是主管；或没有分给谁（这时先按上一行认领） | 发出消息；`state = human`，更新 `last_human_at`、`expires_at`、`round_last_replier_id`；清 `reply_due_at` |
| 转给同事、主管指定 | 操作者是名下同事或主管；对方是本租户启用的账号、且不是当前名下的人 | 没有一轮在进行时先开始一轮（`staff`、`human`）。`assignee_id` = 对方，`assigned_at`、`reply_due_at` 重新写，清 `menu_due_at`、`queued_at`；`phone_touched` 为真时不写 `reply_due_at`。原先已有名下同事、这一轮是 `staff`、`phone_touched` 为假 → `round_origin` 改成 `customer`（R-9.15） |
| 转给组 | 操作者是名下同事或主管 | 没有一轮在进行时先开始一轮（`customer`、`requested`）。`group_id` = 那个组，清 `assignee_id`、`assigned_at`、`reply_due_at`、`menu_due_at`；这一轮是 `staff` 且 `phone_touched` 为假 → 改成 `customer`。`phone_touched` 为假 → 接着「选人」；为真 → 搁着 |
| 顾客在接手中明说要人工 | 这一轮是 `staff`，`phone_touched` 为假 | `round_origin` 改成 `customer`；不发选单、不告诉顾客（R-9.15） |
| 超时收回 | `reply_due_at` 非空且 ≤ 现在 | 那位同事改成离开；提醒主管与他（第 10 节）。顾客要的一轮 → 清 `assignee_id`，没有组的用默认组，接着「选人」；不是顾客要的 → 「结束一轮」 |
| 手机回音、`#hold` | 渠道开着分配 | `state = human`（没有一轮在进行时先开始一轮，`staff`）；`phone_touched = true`；清 `reply_due_at`；在队列里的移出，在等选单的不再等（清 `menu_due_at`）；已有的 `assignee_id` 不动。`#hold` 另把 `hold` 置真、期限 30 天 |
| 结束一轮 | 有一轮在进行 | `round_last_replier_id` 非空就写进 `last_agent_id`；`state = ai`，`hold = false`，下半其余全部清空 |

「结束一轮」由这些引起：名下同事或主管交还；`expires_at` 到了（空闲 24 小时，`#hold` 是 30 天）；排队满 24 小时（`queued_at` + 24 小时）；不是顾客要的一轮超时收回；对话里或管理号码的 `#bot`；Demo 里访客发 `menu`。

另有四件批量的事，各自一个事务、逐段处理：

- **账号停用**：他名下每一段：`phone_touched` 为真 → 清 `assignee_id`，搁着；顾客要的 → 清 `assignee_id`，接着「选人」；不是顾客要的 → 结束一轮。
- **渠道关掉分配**：这个渠道上每一段进行中的对话，下半除 `last_agent_id` 外全部清空（包括 `round_origin`），`state` 不动；各记一条 `unassigned`，原因 `switch_off`。
- **删除组**：先核对它不是默认组、没有类别指着它；它的队列里的对话 `group_id` 改成默认组，`queued_at` 不动；已分配的对话不动（它们的 `group_id` 也改成默认组，以后要回队列时用）。
- **有名额空出来**：见 7.2 末尾。

### 6.4 同时操作

两位同事同时认领或回复同一段没分配的对话：都要先拿到对话的行锁，后拿到的那位看到 `assignee_id` 已经不空，前提不满足，回 409 与当前归谁；回复不会发出（R-9.11，例 6）。

---

## 7. 规则怎么落

规则写成不碰数据库的函数（输入：对话、候选同事、设置、现在的时间；输出：要做的改动），事务与发送由服务层包住。时间一律由调用方传入，测试用可调的时钟（需求第 9 节）。

### 7.1 定组

1. 租户没有未删除的类别：默认组。
2. 调一次模型（D-12）。输入：每个类别的名称与说明、最近 6 条顾客消息（有转人工工具给的原因时一并给）。输出限定为某个类别的编号或「判断不了」，其它输出一律当作判断不了；调用超时或失败也当作判断不了。用哪个模型由配置项定，用量照常记、照常上报（功能名 `assignment_classify`）。
3. 得出类别：该类别的组。
4. 判断不了：发类别选单（WhatsApp 列表消息，按 `position` 排；网页渠道用同样内容的按钮）。之后顾客的下一条消息：
   - 是列表里的一项，或整条消息恰好是某个序号、某个类别的名称：那个类别的组。
   - 其它：用这一条消息再按第 2 步判断一次；仍判断不了，默认组。
5. 选单发出后满 `menu_wait_seconds` 顾客没有回：默认组。

### 7.2 选人

候选人 = 该组的成员里同时满足：账号启用；`presence = online`；手上的对话数 < `max_auto_assigned`；这一轮里没有被收回过、没有自己转出过这段对话（5.9）。

1. `last_agent_id` 在候选人里 → 他。
2. 否则按 `strategy`：
   - `round_robin`：`last_auto_assigned_at` 最早的；为空的排最前，其中 `created_at` 早的在前，再相同按 `id`。
   - `least_busy`：手上的对话数最少的；一样多时按上一条的顺序。
3. 没有候选人 → 进这个组的队列。

**有名额空出来时**（同事上线、手上少了一段、被加进组、上限调高、账号重新启用）：把该租户所有在队列里的对话按 `since` 从早到晚排（相同按 `id`），逐段做一次「选人」，直到没有任何在线同事还有名额。只有一位同事有名额时，这等于「从他各组的队列里取这一轮开始最早、且他是候选人的那段」（R-9.23）；同时有几位同事有名额时，每一段仍按上面 1、2 两步在他们之间选。后台循环每一轮也做一次，作为兜底。

### 7.3 计时（D-10）

后台循环每 5 秒一轮，找出到期的行，逐行开事务、加锁、重新核对条件后才做，所以多个进程同时跑也不会做两次：

| 找什么 | 条件 | 做什么 |
| --- | --- | --- |
| 选单到时 | `menu_due_at` ≤ 现在 | 6.3「选单到时」 |
| 超时收回 | `reply_due_at` ≤ 现在 | 6.3「超时收回」 |
| 排队到期 | `queued_at` + 24 小时 ≤ 现在 | 结束一轮，原因 `queue_expired` |
| 空闲到期 | `state = human` 且 `expires_at` ≤ 现在 | 结束一轮，原因 `idle_expired` |
| 无操作 | `presence = online` 且 `idle_due_at` ≤ 现在 | 改成离开 |
| 页面断开 | `presence = online` 且 `last_seen_at` + 60 秒 ≤ 现在 | 改成离开 |

- 三个可改的时间都在开始计时那一刻算成到期时刻存在行上（`menu_due_at`、`reply_due_at`、`idle_due_at`），所以主管改了数之后，已经在计时的不变，新开始的才按新数（R-9.7）。上限调高会让排队的对话立刻有名额（7.2 末尾，R-9.23）。
- 现状的空闲到期是读的时候才判断、不主动清；有了「手上的对话数」之后必须主动结束，否则到期的对话一直占着同事的名额。
- 「操作」（把 `idle_due_at` 往后推）：登录后调用的这些接口——打开一段对话、回复、发模板、认领、转出、指定、交还、切换上线状态、读提醒、改设置。问变化的那个接口不算。

### 7.4 入站消息的顺序

开了分配的渠道上，一条顾客消息在白名单、管理指令、回音处理之后：

1. 读（没有就建）对话行。
2. 等选单：按 7.1 第 4 步定组、选人；结果在队列里 → 先发「进了队列」那一句，再由机器人回答这一条；已分配 → 发「分到了同事」那一句，这一条只记录。
3. 已分配或搁着：只记录、送到工作台。这一轮是 `staff` 且消息命中现有的要人工关键词 → 6.3「顾客在接手中明说要人工」。
4. 在队列里：机器人回答。顾客又要人工（关键词或转人工工具）→ 回「仍在排队」那一句，不开始新的一轮。
5. 没有一轮在进行：机器人回答；顾客要人工 → 开始一轮。

Demo 实例的导演台对这类渠道的接管与回复接口回 409（R-9.16）。

---

## 8. 接口

都在 `/api/workbench/` 下，JSON；除登录外都要有效会话；改数据的都要防跨站请求头。跨租户的任何编号一律当作不存在（404）。现有前端 nginx 的 `/api/` 规则已经覆盖这个前缀，但来源地址的头要按 4.2 单独处理。

| 方法与路径 | 谁 | 说明 |
| --- | --- | --- |
| `POST /session` | — | 登录：租户代号、用户名、密码 |
| `GET /session`、`DELETE /session` | 登录的人 | 当前账号（用户名、角色、是否必须改密码、防跨站令牌）；退出 |
| `POST /password` | 登录的人 | 改自己的密码 |
| `PUT /presence` | 同事、主管 | 上线、离开 |
| `GET /changes?since=` | 同事、主管 | 自 `since` 起变过的对话摘要、同事的上线状态与手上对话数、未读提醒数；页面每 3 秒调一次 |
| `GET /conversations` | 同事、主管 | 列表；筛选：我名下的、各组的队列、要人工、接手中、全部；可按渠道筛 |
| `GET /conversations/{id}` | 同事、主管 | 消息（分页）、当前状态与归属、分配记录；算一次「操作」 |
| `POST /conversations/{id}/reply` | 见 6.3 | 文本与幂等键（D-18）；24 小时窗口已关回 409 |
| `POST /conversations/{id}/template` | 同上 | 发该渠道登记的 `agent_reply` 模板 |
| `POST /conversations/{id}/claim` | 同事、主管 | 认领或主动接手 |
| `POST /conversations/{id}/transfer` | 名下同事、主管 | 转给同事或转给组；返回对方是否离开状态，由页面在确认前提示 |
| `POST /conversations/{id}/assign` | 主管 | 主管指定 |
| `POST /conversations/{id}/handback` | 名下同事、主管 | 交还给 AI |
| `GET /team` | 同事、主管 | 本租户启用的账号：用户名、角色、上线状态、手上对话数、所在的组 |
| `GET /notices`、`POST /notices/{id}/read` | 登录的人 | 自己的提醒 |
| `GET /settings`、`PUT /settings` | 读：都可；改：主管 | 基础分法、默认组、四个数 |
| `GET/POST /groups`、`PATCH/DELETE /groups/{id}`、`PUT /groups/{id}/members` | 读：都可；改：主管 | 组与成员 |
| `GET/POST /categories`、`PATCH/DELETE /categories/{id}` | 读：都可；改：主管 | 类别 |

- 没开分配的工作台渠道：`claim`、`reply`、`handback` 照 R-4.5，任何账号都能做，不写 `assignee_id`；`transfer`、`assign` 回 409。
- 接手方式不是工作台的渠道：只能看，其余回 409。
- 主管改设置、组、成员、类别，每次写一条 `config_change`，操作人记 `workbench:<用户名>`（R-9.31）。
- 没有开通、停用账号的接口（R-9.4）。
- 前端：现有前端工程里加工作台的页面；生产实例现在不部署前端容器，工作台需要一个只含工作台页面的前端（第 14 节 W-15）。

---

## 9. 运营命令（分配）

加在 CHAT-010 的命令行里，都要 `--actor`、`--reason`，都写 `config_change`：

| 命令 | 做什么 |
| --- | --- |
| `assignment enable --channel` | 核对：渠道的接手方式（含继承的租户默认值）是工作台；租户至少有一位启用的主管。没有默认组时自动建一个（D-17）。之后置 `assignment_enabled` |
| `assignment disable --channel` | 6.3「渠道关掉分配」，再清 `assignment_enabled` |
| `channel-template add` / `remove` | 登记、移除渠道的模板（5.11） |

CHAT-009 里改渠道接手方式、改租户默认接手方式的操作加一条校验：受影响的渠道还开着分配就拒绝（R-9.32）。

---

## 10. 提醒

| 什么时候 | 页面内提醒给谁 | WhatsApp |
| --- | --- | --- |
| 某个组的队列从空变成有对话 | 该租户每位启用的主管（`queue_waiting`） | 发给登记了提醒号码的主管，模板 `queue_reminder` |
| 每次超时收回 | 每位启用的主管（`reply_timeout`）；被收回的同事（`reclaimed_from_you`） | 只发给主管，模板 `timeout_reminder` |

- 页面内提醒存在 `workbench_notice`，不在线的留到下次登录（R-9.28）。
- WhatsApp 提醒用对话所在渠道的号码发；该渠道没有登记对应用途的模板，或主管没有登记号码，就只有页面内提醒，并记一行日志。
- 同一位主管 5 分钟内最多一条 WhatsApp（D-15）。
- 模板由 Acuven 人员在租户的 WABA 里提交、过审后用运营命令登记。建议的正文（参数只有组名、条数，D-16）：
  - 排队：`「{{1}}」有新的对话在排队，请到工作台查看。此号码不处理回复。`
  - 超时：`「{{1}}」有 {{2}} 段对话超时未回复，已被系统收回，请到工作台查看。此号码不处理回复。`
- 主管如果回了这条提醒，这条回复就是一条普通的入站消息，机器人按该渠道的规则对待；不做特殊处理。
- 发送失败不重试、不影响分配，记日志。

---

## 11. 顾客看到的话术（D-19）

只在开了分配的渠道上用；语言按现有的做法取顾客用的那种。

| 时候 | 中文 | English | Bahasa Melayu |
| --- | --- | --- | --- |
| 定组后直接分到了同事 | 好的，已为您转给同事，请稍等一下。 | Of course - I've passed you to a colleague, one moment please. | Baik, saya telah serahkan kepada rakan sekerja saya, sila tunggu sebentar. |
| 定组后进了队列 | 好的，已为您转给同事。同事现在不在线，上线后会在这里回复您；这期间您可以继续问我。 | Of course - I've passed this to a colleague. They're offline right now and will reply here once they're back; meanwhile you can keep asking me. | Baik, saya telah serahkan kepada rakan sekerja saya. Mereka tiada dalam talian sekarang dan akan membalas di sini nanti; sementara itu anda boleh terus bertanya kepada saya. |
| 排队中顾客又要人工 | 您的对话还在排队，同事上线后会回复您；这期间您可以继续问我。 | You're still in the queue - a colleague will reply once they're online; meanwhile you can keep asking me. | Perbualan anda masih dalam giliran; rakan sekerja saya akan membalas apabila mereka dalam talian. Sementara itu anda boleh terus bertanya kepada saya. |
| 类别选单的开头 | 请问您想咨询哪一类？ | Which of these is it about? | Pertanyaan anda berkaitan yang mana satu? |

主动接手、主管指定、转出、超时收回、一轮结束，都不告诉顾客（R-9.10、P-30）。

---

## 12. 其它

- **Demo 实例**：工作台与分配在 Demo 实例上也有。每晚重置（`tasks/cleanup.py`）按 D-20 处理演示租户。
- **预付费租户被停用**（Q-26）：按 D-21。停用时那条固定话术照 DESIGN §10；开了分配的渠道上，它之后的转人工就是「开始一轮」。
- **租户停用后的删除**（N-4）：30 天内删除该租户的对话时，同时删 `conversation`、`assignment_event`、`workbench_notice`、会话、登录记录、组、类别、设置，最后删账号。
- **换了接手方式的渠道**：`conversation` 行留着，`last_agent_id` 不清；重新开分配后仍然有效。

---

## 13. 对已批准文档的改动

**DESIGN.md**（随本文同一个 PR 改；需求第 7 节「出设计时改」列的那些）：

| 位置 | 改成 |
| --- | --- |
| 抬头 2026-12-07 一句 | 指向本文；「待出分配的设计时改写」去掉 |
| §3「不搬」 | 「多人分配」从不在范围改为：阶段 2 在工作台里做，见本文 |
| §5.1 | `handover_config` 一行的「工作台账号（阶段 2）」指向本文第 5 节；实体图下加一句：对话、同事账号、组、类别、分配记录见本文 |
| §5.4 | 运营命令增加本文 4.3、第 9 节的命令 |
| §8.1 | 状态放在 `conversation` 表（D-1）；开了分配的渠道：`requested` 的超时按 R-9.27，排队时 AI 继续回答，接手中也识别顾客要人工，见本文第 6、7 节 |
| §8.2 | `on_requested` 的工作台一栏：开了分配的渠道是「定组、选人」 |
| §8.3 末句 | 导演台对开了分配的渠道只读 |
| §8.4 | 「不做」里去掉「指派规则」；末段「补一份短设计」改为指向本文 |
| §11 | 加一句：同事账号与分配记录的保留与删除见本文第 3、12 节 |
| §12 阶段 2 | 内容加对话分配；前提改为本文批准；出口加需求第 9 节的例 1～11 |
| §13 CHAT-020 一行 | 允许路径加一版迁移与 `conversation` 的模型；验收加「状态存在 `conversation` 表」（D-1） |

**别的文档**：SCHEMA_PHASE0.md、SUPPORT_CONTRACT_V1.md、REQUIREMENTS_ASSIGNMENT.md 都不改；REQUIREMENTS.md 第 7 节对照表最后一行的「待出设计」改为指向本文。

---

## 14. 任务拆分草案

只是草案，不写进 `.platform/`；登记时按当时的代码核对路径、定编号，并按 `CLAUDE.md` 跑设计预审（全部任务都碰个人数据或状态机）。一任务一层；每个任务合并后都能单独通过 CI。🔍 = 改状态机或个人数据，走冷审。

| 代号 | 层 | 内容 | 对应例子 | 依赖 |
| --- | --- | --- | --- | --- |
| W-01 🔍 | 数据库 | 账号、会话、登录记录三张表与模型 | — | CHAT-017 |
| W-02 🔍 | 规则 | 密码摘要、锁定规则、账号与会话服务（含最后一位主管的校验） | — | W-01 |
| W-03 🔍 | 接口 | 登录、会话、改密码接口；账号的运营命令 | — | W-02、CHAT-010 |
| W-04 🔍 | 数据库 | 设置、组、成员、类别、分配记录、提醒、模板各表；`conversation` 的分配列；`channel`、`chat_messages` 各加一列 | — | W-01、CHAT-020 |
| W-05 🔍 | 规则 | 选人、队列、上限、两种基础分法、上一位同事（不碰数据库的函数与它的事务封装） | 1、2、8、10 | W-04 |
| W-06 🔍 | 规则 | 6.3 的手动操作：认领、主动接手、转、指定、交还、结束一轮、同时操作 | 6 | W-05 |
| W-07 🔍 | 规则 | 后台循环：超时收回、排队到期、空闲到期、上线与离开 | 4、5、9、11 | W-06 |
| W-08 | 规则 | 定组：类别判断的模型调用、类别选单 | 3 | W-05 |
| W-09 🔍 | 规则 | 入站接线（7.4）：AI 何时回答、话术、手机回音、`#hold`、`#bot`、导演台只读 | 7 | W-07、W-08、CHAT-021 |
| W-10 | 规则 | 提醒：页面内提醒、WhatsApp 模板提醒与限流 | 4、5 | W-07 |
| W-11 🔍 | 接口 | 对话接口：变化、列表、详情、回复、模板、认领、转、指定、交还、同事列表、提醒 | 6 | W-03、W-09、W-10 |
| W-12 | 接口 | 主管的设置、组、成员、类别接口与改动记录 | — | W-11 |
| W-13 | 接口 | 分配开关与模板的运营命令；账号停用、关开关、删组的批量处理 | — | W-06、CHAT-010 |
| W-14 | 规则 | 每日清理（D-22）；Demo 每晚重置（D-20）；租户删除（第 12 节） | — | W-04 |
| W-15 | 部署 | 工作台前端的构建与两个实例的部署；来源地址的转发规则与实测（4.2） | — | W-03 |
| W-16 | 前端 | 登录、改密码、对话列表与详情、回复、交还 | 端到端例 1 | W-11、W-15 |
| W-17 | 前端 | 上线状态、认领、转、指定、队列、提醒 | 端到端例 3、5、6 | W-16 |
| W-18 | 前端 | 主管的设置页 | — | W-12、W-16 |

阶段 2 的出口照需求第 9 节：例 1～11 各有自动化测试，例 1、3、5、6 另在浏览器里走一遍；真模型判断类别抽 20 条人工看。

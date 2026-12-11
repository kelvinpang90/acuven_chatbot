# TODO — 开发任务清单

> 最后更新：2026-12-11

---

## 本文件的约定

1. 一个 session 做一个编号任务：读本文件 → 做完 → 验收 → 开 PR，中途不需要逐步审批。
2. **对计划本身有异议时才停下来讨论**，不要在每个任务上重新走一遍「先计划、等确认」。
3. 做完把 `[ ]` 改成 `[x]`，并在该任务下补一行记录：做了什么、偏离了什么、验证到什么程度。复选框只允许 `[ ]` / `[x]`。
4. 本文件里**没有**的工作（临时需求、探索型任务）才需要先写计划、等确认。
5. 任务编号 `CHAT-TASK-NNN`（OpenClaw `project_id` 为 `chatbot`）。阶段 0 的拆分草案在
   [docs/product/DESIGN.md](product/DESIGN.md) 第 13 节，阶段 2 工作台与对话分配的（W-01～W-21）在
   [docs/product/DESIGN_WORKBENCH.md](product/DESIGN_WORKBENCH.md) 第 14 节，CRM 衔接的（L-T1～L-T10）在
   [docs/product/DESIGN_CRM_LINK.md](product/DESIGN_CRM_LINK.md) 第 11 节；登记一项时按当时的代码重新核对路径，写进 `.platform/tasks.yaml`，
   再把下面对应的「待登记」行换成带编号的一行。
6. 合并 Chatbot（E-21）之前的历史任务记录冻结在 [tasks/todo.md](../tasks/todo.md) 与 [tasks/todo-v1-mvp.md](../tasks/todo-v1-mvp.md)，只读不续写（Q-25）。

---

## 规划（OpenClaw planning-v1）

> 下面两个标记之间的块由 OpenClaw 控制面按固定格式解析，决定下一项任务；只管「做什么、先做什么」，执行权限仍以 `.platform/tasks.yaml` 为准。格式不对整块作废，项目 fail closed。

<!-- 块内每一行只能是下面三种格式之一（空行可以有，别的内容一律不行，包括注释）：
     当前计划：`1. `<任务 id>` <标题>`，从 1 连续编号，最多 20 项；每一项都必须在 tasks.yaml 登记为 ready，第一项就是下一次「开启」的任务。
     已阻塞：  `- `<任务 id>` <标题>｜阻塞：<原因>` 或 `- 待登记：<标题>｜阻塞：<原因>`（分隔符是全角竖线）。
     后续计划：`- `<任务 id>` <标题>` 或 `- 待登记：<标题>`。
     任务 id 必须符合控制面登记的 task_id_pattern，全块不重复；tasks.yaml 里每个 ready 任务都必须出现在块里。
     「待登记」行不带 id，只给人看，不会变成可执行的东西。三个标题与两个标记逐字不改。 -->

<!-- openclaw:planning-v1:begin -->
### 当前计划
1. `CHAT-TASK-018` 白名单：回调只回答渠道允许的顾客，名单外不回答也不留记录
2. `CHAT-TASK-022` 共存号的历史与联系人同步数据原样落盘，按租户保留期清理
3. `CHAT-TASK-024` WhatsApp 号码接入要用的 Graph 请求：换令牌、核对号码、订阅、触发同步、查看状态
4. `CHAT-TASK-030` 运营命令接入 WhatsApp 号码：换令牌并建渠道、订阅回调、查看号码状态

### 已阻塞
- `CHAT-TASK-015` 网页聊天、导演台、自动演示与演示数据都在行业演示渠道里运行，删掉存储的过渡用法｜阻塞：依赖 014 合并部署，且 Kelvin 先跑过迁移命令
- `CHAT-TASK-017` 审计三张表加租户、渠道与顾客列，历史行归到行业演示渠道，去掉运行时建表｜阻塞：依赖 015 合并部署，且会话先改好部署演练脚本
- 待登记：阶段 0 真机验收：Demo 实例抽演一段行业对话与一次 CRM 接手（Kelvin）｜阻塞：要等 CHAT-005～027 全部合并部署、Demo 实例就绪；须 Kelvin 拿手机做，自动任务做不了

### 后续计划
- 待登记：导入机器人时核对工具名（028 只在启动时与调用时核对）
- 待登记：CHAT-020 之一 建对话表并把 Redis 里现有的接手标记搬进去（数据库）
- 待登记：CHAT-020 之二 统一接手状态机、到期主动结束与手机回音、CRM 收件箱两种通道（规则）
- 待登记：CHAT-019 管理指令按渠道配置并接进回调（排在 020 之后）
- 待登记：CHAT-021 回调回音、CRM 接口与导演台接到统一状态机
- 待登记：CHAT-023 回调接上 coexistence，连同触发同步的运营命令
- 待登记：CHAT-025 生产实例的部署，阶段 0 无公网入口（会话做）
- 待登记：CHAT-026 仓库根说明与数据流文档按合并后更新（会话做）
- 待登记：阶段 2 W-01 工作台账号、会话、登录记录、页面内提醒四张表与模型
- 待登记：阶段 2 W-02 工作台密码摘要、锁定规则、账号与会话服务
- 待登记：阶段 2 W-03 工作台登录、会话、改密码接口与账号的运营命令
- 待登记：阶段 2 W-04 分配的各表、对话行的分配列与相关表加列
- 待登记：阶段 2 W-05 选人、队列、上限、两种基础分法与上一位同事
- 待登记：阶段 2 W-06 分配的手动操作与入站引起的三种操作
- 待登记：阶段 2 W-07 批量处理：账号停用与到期、关开关、删组，最后一位主管的校验
- 待登记：阶段 2 W-08 定组：类别判断的模型调用与类别选单
- 待登记：阶段 2 W-09 分配的后台循环：各种到期、上线与离开、回复结果不明
- 待登记：阶段 2 W-10 主管提醒：页面内提醒、WhatsApp 模板提醒与限流
- 待登记：阶段 2 W-11 入站消息接上分配：AI 何时回答、话术、转人工工具、手机回音、导演台只读
- 待登记：阶段 2 W-12 工作台读的接口：变化、列表、详情、同事名单、提醒、上线与离开
- 待登记：阶段 2 W-13 工作台操作的接口：回复、模板、认领、转、指定、交还
- 待登记：阶段 2 W-14 主管的设置、组、成员、类别接口与改动记录
- 待登记：阶段 2 W-15 分配开关与模板的运营命令，改接手方式前的校验
- 待登记：阶段 2 W-16 每日清理与 Demo 重置
- 待登记：阶段 2 W-17 工作台前端的构建与两个实例的部署（会话做）
- 待登记：阶段 2 W-18 工作台前端：登录、改密码、对话列表与详情、回复、交还
- 待登记：阶段 2 W-19 工作台前端：上线状态、认领、转、指定、队列、提醒
- 待登记：阶段 2 W-20 工作台前端：主管的设置页
- 待登记：阶段 2 W-21 工作台的配置步骤与数据流文档
- 待登记：CRM 衔接 L-T1 关联 CRM、负责人与绑定账号的加列和约束（数据库）
- 待登记：CRM 衔接 L-T2 关联渠道校验、可见范围、负责人条件写入、进入令牌与绑定账号规则
- 待登记：CRM 衔接 L-T3 从 CRM 进入工作台的接口，各接口套上可见范围，变化接口报已不可见
- 待登记：CRM 衔接 L-T4 推送范围、对话编号与两种回复事件、读负责人、负责人通知接口、旧回复接口回已移走
- 待登记：CRM 衔接 L-T5 副本删除事件的入队与不进死信
- 待登记：CRM 衔接 L-T6 开通绑定账号、渠道打开与关掉关联的运营命令
- 待登记：CRM 衔接 L-T7 工作台前端接住从 CRM 进入与已不可见的对话
- 待登记：CRM 衔接 L-T8 删掉 CRM 发回复的接口与 CRM 收件箱接手通道（等 CRM 收件箱改只读上线）
- 待登记：CRM 衔接 L-T9 去掉接手方式 CRM 收件箱的迁移
- 待登记：CRM 衔接 L-T10 配置步骤与数据流文档
<!-- openclaw:planning-v1:end -->

---

## 任务记录

### 阶段 0（合并 Chatbot，E-21；设计见 [docs/product/](product/)）

- [x] **CHAT-001 健康检查报出提交 SHA**（会话，PR #7）
  - 镜像构建时注入 `GIT_SHA`，`/health` 返回 `{"status":"ok","commit":"<sha>"}`；未注入为 `unknown`，有测试。
- [x] **CHAT-002 CI**（会话，PR #6）
  - `unit`（后端 pytest，Python 3.13 与镜像一致）、`frontend`（`npm ci` + 构建）；顺带修掉两处依赖本机 `.env` 才过的测试。
- [x] **CHAT-003 部署工作流达到 D1–D5**（会话，PR #8；改名跟进 PR #9）
  - 按触发提交的 SHA 构建、起容器，经公网 `/health` 报出该 SHA 才绿；保留主机部署锁；只清理本项目的旧镜像。
  - 线上验证：`228ca04`、`568bc63` 两次部署健康检查均报出对应 SHA；`/api/bots` 200、`/webhook/whatsapp` 不带参数 403。
- [x] **CHAT-004 OpenClaw 接入契约**（会话）
  - `.platform/` 三个文件（`project_id` `chatbot`，首个登记任务 CHAT-TASK-005）、本文件的 planning-v1 块、`CLAUDE.md` / `AGENTS.md` 补模板规则。
  - Worker 沙箱里跑的检查只有 `lint.check`（ruff 静态检查，规则见仓库根 `ruff.toml`，CI 的 `unit` job 逐字同跑）；
    规则是 ruff 经典默认（`E4`、`E7`、`E9`、`F`），不做格式化（Kelvin 2026-11-26 选）。现有 56 处：后端 3 处直接修掉；
    37 处是 `test_crm_send_template.py` 从另一个测试文件导入 pytest fixture 的误报，在 `ruff.toml` 里只对这个文件免 `F811`；
    `tasks/review/task-*/` 下历史探针与复现脚本里的 16 处不纳入检查（这些目录排除；审查工具本身照查）。
  - **CHAT-TASK-005 的前置条件**：它合并即部署，Demo 部署的 `backend/.env` 没有 `CHATBOT_ENV=demo` 时新容器起不来、Demo 一直停着（没有自动回滚）。
    所以控制面把本项目的 Worker 从 `none` 改成 `windows-native` 之前，先由 Kelvin 在 VPS 上加这一行并核实，结果记在这里。
    现在就加是安全的：compose 以环境变量传入，设置类忽略未知的环境变量，镜像里没有 `.env` 文件。
    （本想把 005 先放进计划块的「已阻塞」，但 `onboard check` 要求当前计划第 1 项是 ready 任务，接入会因此不过。）
  - **核实结果（2026-11-30，已满足）**：VPS 上 `/opt/ai_chatbot/backend/.env` 第 29 行是 `CHATBOT_ENV=demo`，全文件只此一处；
    `docker-compose.prod.yml` 的 backend 以 `env_file: ./backend/.env` 传入；运行中的 `ai_chatbot_backend`（镜像 `8a99bee`）里 `printenv CHATBOT_ENV` 为 `demo`。
- [x] **后端镜像去掉自动重载，启动失败时容器退出**（会话，杂事，未编号）
  - `backend/Dockerfile` 的 CMD 去掉 `--reload`；本地 `docker-compose.yml` 用 `command:` 加回来，挂源码改代码照样热重载。
  - 原因：带 `--reload` 时 uvicorn 在子进程里跑应用，应用起不来只是子进程退出，重载器留着等文件变化，容器一直 Up，开关配错看起来像部署成功。
  - 本机实测（uvicorn 0.52.4，加载不存在的模块）：不带 `--reload` 立即退出、退出码 3；带 `--reload` 8 秒后仍在运行。
    生产 compose 是 `restart: unless-stopped`，所以线上表现为容器反复重启，部署的健康检查报不出新 SHA 而变红。
- [x] **删除已停用的网关入口 `/internal/whatsapp/inbound`**（会话，杂事，未编号；Q-18 ①）
  - 删掉 `routers/internal_whatsapp.py` 与它的测试、`main.py` 里的挂载、设置项 `internal_shared_secret` 和示例配置里的 `INTERNAL_SHARED_SECRET`；两处提到它的注释一并改掉。
  - `whatsapp_gateway` 2026-08-31 起停用、零流量。`dispatch_message` 留着，Meta 回调照用。
  - CHAT-TASK-005 的登记跟着改：仅 Demo 路由清单与仅 Demo 配置项清单里去掉网关入口与它的口令。
  - VPS 上 `backend/.env` 里的旧 `INTERNAL_SHARED_SECRET` 没动：compose 以环境变量传入，设置类忽略未知变量，留着无害；不再有读它的代码，此前的轮换问题随之作废。
- [x] **CI 加 `integration` job，跑要真实 MySQL 的测试**（会话，杂事，未编号；为登记 CHAT-TASK-006 铺路）
  - 照 Stock Core：`integration` job 起一个 `mysql:8.0` 服务容器（账号只在 CI 机器上），只跑标了 `integration` 的测试；`unit` 改为 `-m "not integration"`。
    `.platform/project.yaml` 的必需检查加上 `integration`；`CLAUDE.md` / `AGENTS.md` 的登记约定同步。
  - 连接串由 `CHATBOT_TEST_MYSQL_URL` 给出：本机没设时这些测试跳过（全量命令照跑），CI 上没设则失败，防止 job 全部跳过还亮绿。
  - 第一条真库测试 `backend/tests/test_audit_mysql.py`：审计日志自己建三张表、写入后从另一条连接读回（utf8mb4、JSON、DECIMAL），重启后再建表不动已有数据——也就是 CHAT-006 基线迁移要接管的那种库。
  - 本机：`lint.check` 通过；`-m "not integration"` 1471 passed；没设连接串时 3 条跳过、设 `CI` 时 3 条失败。真库上的结果只看 PR 的 CI。
  - 合并后由 Kelvin 在分支保护里把 `integration` 设为必需检查。
- [x] **CHAT-007 镜像带上迁移、部署时先跑迁移且失败不切容器、启动时核对实例记录**（会话，未登记进 `.platform/`；方案 Kelvin 2026-12-08 确认）
  - **镜像**：`backend/Dockerfile` 多拷贝 `alembic.ini` 与 `migrations/`。
  - **部署**：拉完镜像之后、`up -d` 之前跑 `deploy/migrate.sh`——用新镜像起一次性容器（`compose run`，环境变量与网络和正式容器同源）跑 `alembic upgrade head`。
    失败则远端脚本在这一行结束，走不到 `up -d`，原来的容器继续服务，工作流红。`MYSQL_URL` 没设、连不上、`CHATBOT_ENV` 与库里记录不一致，都在这一步、切换之前暴露。
  - **启动核对**：`tenancy/db.py` 的 `check_database`，lifespan 在 `instance.check` 之后调用。没有 `chatbot_instance` 表、没有行、与 `CHATBOT_ENV` 不一致、连不上或读不到，都拒绝启动（进程退出，容器按重启策略反复重启）。
    **Demo 的 `MYSQL_URL` 从此必填**；容器启动那一刻 MySQL 不可用时会一直重启到它可用，不再像以前那样不带审计日志先跑起来。运行中 MySQL 掉线不受影响。
  - **回滚**：`migrate.sh` 来自被部署的提交，回滚到 007 之前的提交时没有这个文件，自动跳过迁移。回滚到比库旧的提交（有了 `0003` 之后才会遇到）时旧镜像不认识库里的版本号，迁移步骤会失败、不切容器；
    这时手动运行 Deploy 工作流并关掉 `migrate`，旧代码跑在新表结构上（Kelvin 2026-12-08 选：这次就加这个开关）。所以**以后的迁移要让上一版代码还能跑**（只加不删、不改含义），否则跨迁移回滚不成立。
  - **部署演练**：`deploy/rehearse.sh`，在 CI 的 `integration` job 里用提交里的 `docker-compose.prod.yml`、`deploy/migrate.sh` 与本提交构建的镜像跑四步，从「Demo 库今天的样子」（审计表有数据、没有 `alembic_version`）开始：库没迁移时镜像拒绝服务；首次部署迁移这个库、数据还在；
    迁移被拒时 `migrate.sh` 非 0 退出、后端还是原来那个容器、仍在运行、仍报旧版本；改好后切换到新版本。机器上已有同名容器或 `proxy_net`、`data_net` 网络时拒绝运行。
  - **测试**：单元测试自动把启动核对换掉（`conftest.py` 的 `_no_instance_database`；审查方把它改成空操作实跑，14 个文件 113 条测试变红，都靠它），核对本身的测试用 `database_check` 标记要回真的；真库上的各种拒绝情形标 `integration`。
  - **本地开发栈**：`docker-compose.yml` 启动前先跑迁移、等 MySQL 健康；`backend/migrations` 与 `app` 一样挂进容器。
  - **偏离设计草案第 13 节那一行的路径**：多了 `tenancy/db.py`（核对函数放在已有的连接与核对旁边，而不是 `main.py`）、`conftest.py`、`test_tenancy_db.py`、`deploy/rehearse.sh`、`ci.yml`、本地 compose、
    手动部署的 `migrate` 开关，以及 `config.py`、`.env.example`、`docker-compose.prod.yml` 里「`MYSQL_URL` 不设 = 审计日志关闭」的注释。
  - **合并前的前置条件（Kelvin 2026-12-08 在 VPS 上核实，两条都满足）**：Demo 部署的 `backend/.env` 里 `MYSQL_URL` 已设、指向 Demo 的 `ai_chatbot` 库；该账号在这个库上有建表、建索引、建外键的权限。
  - **线上验证（2026-12-08，PR #28 合并提交 `6290129`）**：部署工作流成功。日志里迁移那一步在 Demo 库上依次执行了 `0001`、`0002`，之后两个容器才被重建；
    公网 `/health` 报出 `6290129`，`/api/bots` 200，`/webhook/whatsapp` 不带参数 403，首页 200。新容器能起来，本身说明启动核对读到了 `demo` 这条实例记录。
    没验：没有连库核对三张审计表的行数（会话不连生产库；迁移对已存在的表是 `CREATE TABLE IF NOT EXISTS`，演练与测试里数据都在）；没有真机抽演 WhatsApp 对话；
    这次迁移一次成功，「失败时远端脚本停在那一行」在真实部署上仍没有发生过。
  - **冷审第 1 轮（PR #28）**：无 P1，1×P2 + 5×P3，都采纳。`engine_from_url` 因此多了三样：密码里有没编码的 `/` 时解析器的报错会带出密码前半段，改成不带原文的拒绝；
    `hide_parameters`（以后的数据迁移出错时，SQLAlchemy 不再把绑定的值附在报错后面打进公开的部署日志；MySQL 自己的报错如 `Duplicate entry '…'` 仍会带值，
    所以**搬个人数据的迁移（CHAT-017、CHAT-020）要自己接住报错、改写后再抛**，登记时写进任务）；启动核对加 5 秒读超时（MySQL 接了连接却不应答时，不再永远卡住不退出）。
    `migrate.sh` 失败时的提示改成明说「不要靠关掉 `migrate` 绕过」；演练改为从「Demo 库今天的样子」（审计表有数据、没有 `alembic_version`）开始，并核对被拒的原因。
  - **冷审第 2 轮（只审修订）**：通过，无 P1、P2，修订没有引入回归；4×P3 都采纳（注释说过头、读超时测试在回归时是卡死而不是变红、演练日志切掉了被拒原因、本记录里一句过时的话）。
    留下一条没做：手动部署关掉 `migrate` 时没有任何保护（只改了提示）。「`up -d` 之前无条件用新镜像先跑一遍启动核对」留到 CHAT-025 一起做，那时生产实例也走这条流程。
  - **部署红在迁移那一步时怎么办**：原来的容器还在服务，先看日志里的原因，修好后重跑；**不要**关掉 `migrate` 重跑（那样会跳过迁移直接切，新容器在没迁移的库上拒绝启动）。
    若是 `0002` 建表建到一半失败（例如账号权限不够）：库里会留下几张新表而没有实例记录那一行，之后每次迁移都报 `has no row`；要先手工删掉已建的六张新表里存在的那些（按建表的逆序删，否则外键会挡：`config_change`、`channel`、`bot`、`meta_app`、`tenant`、`chatbot_instance`；三张审计表不要动），再重跑。
  - **没在演练里的**：迁移语句跑到一半失败；ssh-action 在失败那一行结束远端脚本（审查方按 drone-ssh 的规则重建脚本、打桩实跑过五种情形，不是真 SSH）；主机的 compose 版本；Demo 库账号的真实权限。
  - **待清理**：`app/instance.py` 与 `app/tenancy/db.py` 各有一个 `InstanceError`（005、006 各自建的）；启动时两种都可能抛出，都让进程退出，行为没问题，这次没有合并。
    `services/mysql_url.py` 的 `dsn` 在地址不可用时打一行「… is off」，对迁移与启动核对来说实际是拒绝，措辞不准，没改（审计日志也在用它）。
- [x] **CHAT-008 渠道凭据加密存放与主密钥轮换**（Worker，2026-12-08 登记；PR #30）
  - 做法在任务里写死：AES-256-GCM，主密钥 `CHATBOT_SECRETS_KEY`，轮换期间旧密钥 `CHATBOT_SECRETS_KEY_PREVIOUS`；示例配置已由会话在登记时加好。
  - **之后的前置条件**：008 合并不需要主密钥（没配时应用照常启动）。但从第一个要读库里凭据的任务（CHAT-011、012）合并部署之前，
    要先由 Kelvin 在 VPS 的 Demo 环境配置里加上 `CHATBOT_SECRETS_KEY`、重建容器（只 restart 读不到新值）并核实，结果记在这里；
    登记 011 时把这一条写进它的前置条件。主密钥丢了，库里的凭据都要重新录入。
- [x] **CHAT-009 租户配置服务层之一：租户与 Meta App**（Worker，2026-12-08 登记；PR #33）
  - 设计草案里的 CHAT-009 预审估计超过 1500 行，登记时拆成两个任务：009 做公共部分与租户、Meta App、重新加密；机器人与渠道是 CHAT-TASK-027。
    草案里依赖 009 的任务（010、011）登记时改为依赖 027。
- [x] **CHAT-027 租户配置服务层之二：机器人与渠道**（Worker，2026-12-08 登记；编号接在草案的 026 之后；PR #35）
  - 改渠道接手方式的操作在这一项里：工作台设计第 14 节的 W-15 写的是依赖 CHAT-009，登记 W-15 时改为依赖 027。
  - 接手方式与渠道其他属性的搭配（不是 coexistence 的渠道选手机 App、阶段 2 之前选工作台）这一项不校验，待 Kelvin 定由哪个任务管。
- [x] **CHAT-010 容器内运营命令**（Worker，2026-12-08 登记；PR #38）
- [x] **CHAT-011 运营命令生成 Demo 租户**（Worker，2026-12-09 登记；PR #44）
  - 设计草案里的 CHAT-011 登记时拆成两个任务：011 只往库里写 Demo 租户（运营命令 `demo seed`），机器人与工具改为从库里读是 CHAT-TASK-028。
    原因：机器人从库里读的代码一上线，库里就必须已经有行业演示租户；拆开后运营者可以先在线上跑 `demo seed`、核对，再合并 028。
  - **合并部署之后、CHAT-TASK-028 合并之前，运营者（Kelvin）要做三步，结果记在这里**：
    1. VPS 的 Demo 环境配置里加 `CHATBOT_SECRETS_KEY`（32 字节随机值的 base64），重建 backend 容器（只 restart 读不到新值）。主密钥丢了，库里的凭据都要重新录入，要另外备份。
    2. 在 backend 容器里运行 `python -m app.tenancy.cli demo seed --actor <你的名字> --app-id <Acuven Connect 的 App 编号> --app-name "Acuven Connect" --waba-id <demo 号的 WABA 编号> --display-number <demo 号>`。
    3. 运行 `python -m app.tenancy.cli tenant show --slug industry-demo` 与 `python -m app.tenancy.cli credentials check`，核对五个机器人、demo 号渠道（回复范围 everyone）与凭据全部能用当前密钥解开。
  - **2026-12-10 三步已做**（Kelvin 让会话代做）：
    - 第 1 步：先备份 `backend/.env`，再追加主密钥。主密钥在 VPS 上生成，没有打印。然后只用 prod compose 文件重建 backend，镜像沿用已部署的那个。
      主密钥已由 Kelvin 另外备份到 Bitwarden（单独一条 Secure Note），2026-12-10 用 sha256 前 16 位核对过，与 VPS 上正在用的一致；做法与 ai_billing_hub 的主密钥备份、核对相同。
    - 第 2 步：App 编号、WABA 编号、显示号码先用渠道自己的令牌调 Graph API 核对过，App 名称按 Meta 上现在的名字填 `Acuven Connect Chatbot Demo`。
      结果：租户 `industry-demo`（id 1）、Meta App（id 1）、demo 号渠道（id 1，menu，everyone，每日限额 500）、五个机器人（food、hotel、realestate、retail、saas）。
    - 第 3 步：`tenant show` 与上面一致；`credentials check` 三列都能用当前密钥解开。再跑一次 `demo seed`，什么都没写。
    - 之后 `/health`、`/api/bots`（200）、`/webhook/whatsapp`（不带参数 403）都正常。
- [x] **CHAT-028 机器人与工具改为按租户从库里读**（Worker，2026-12-09 登记为 blocked；设计草案 CHAT-011 的后一半；PR #48）
  - 没有行业演示租户时 Demo 实例拒绝启动（故意的：部署变红，而不是悄悄没有机器人）。所以登记为 blocked，两个前置条件都满足后由运营者的 PR 改成 ready、移进当前计划：
    1. 上面 011 的三步做完（Kelvin）。
    2. 会话改 `deploy/rehearse.sh`：迁移之后用一次性容器跑 `demo seed`（一次性主密钥、短示例凭据），否则 CI 的部署演练里应用同样拒绝启动、`integration` 必红（登记冷审 P1-3）。
  - **2026-12-10 两个前置条件都已满足**（第 1 条见上面 011 的记录，第 2 条是 PR #46），改成 ready 时按 011 合并后的代码补了条目：`test_seed_demo.py` 的守卫放开 `app/bots/registry.py`；写明读取函数自己取连接、不导入服务层与 vault；`test_instance.py` 复用 `test_seed_demo.py` 的假凭据（PR #47 冷审 P1-1、P2-1、P2-2、P3-3）。
  - **028 上线之后，改机器人的 JSON 不会自己生效**：Demo 从库里读机器人，合并改 JSON 的 PR、部署变绿之后，要在 Demo 容器里再跑一次 `demo seed`（它只替换有改动的机器人）。CI 看不出这个差别。
  - **待登记**：导入机器人时就核对工具名（027 留给 011 的那一项）。028 只在启动时与调用时核对；放进服务层会牵动 027 已有的测试（那里导入的机器人声明了不存在的工具），另登一个小任务。
    在那之前，用运营命令导入声明了未知工具的机器人，下次重启时应用会拒绝启动。
- [x] **CHAT-012 渠道解析，发送与取媒体按渠道凭据**（Worker，2026-12-09 登记为 blocked）
  - 028 合并部署后由运营者的 PR 改成 ready（另一个前置条件「主密钥已另外备份」2026-12-10 已满足，见上面 011 的记录）。发送不再读 `WHATSAPP_ACCESS_TOKEN`，改读库里 demo 号渠道的业务令牌，从那时起主密钥丢了 Demo 就发不出消息；该环境变量在 013 之后才删。
  - **2026-12-10 改成 ready**：按当时的 master（028 已上线）重跑设计预审 READY、无发现；冷审 7 条（3×P2 跑出来的）都补进了条目：CI 里号码编号为空时假渠道用示例值、每个测试前后清 resolve 的缓存、令牌字段叫 business_token、resolve 不导入 service 与 seed_demo、真库测试改 settings 的 mysql_url、db.InstanceError 也算读库失败、断言 ChannelUnavailable 时没有发出请求、test_crm_send.py 的辅助函数不改签名；014 的 slug 改经 registry 的 demo_tenant() 取。
  - **012 上线之后**：① 用真手机核对一次——给 demo 号发一条看到回复，再从 CRM 回一条（CI 与部署演练都不发消息，验不到解密出的令牌真能发出）。② 发送改读库里的令牌，`.env` 里的 `WHATSAPP_ACCESS_TOKEN` 换了也不会跟着变，要另外用 `channel set-business-token` 改库里那份。
  - **2026-12-10 已上线并核对**：Worker 的 PR #53 合并（`f78bda3`），自动收尾 #54。部署变绿，`/health` 报出该提交，`/api/bots` 200，`/webhook/whatsapp` 403，后端日志近 70 分钟没有 ChannelUnavailable 与报错。Kelvin 用真手机核对：给 demo 号发消息收到回复、从 CRM 回复手机收到，收发都正常——库里解密出的令牌能发出。
- [x] **CHAT-013 回调按号码找渠道并按其 App 验签**（Worker，2026-12-10 登记为 blocked；设计草案 CHAT-013 的前一半；PR #57）
  - 012 合并部署后由运营者的 PR 改成 ready。
  - **2026-12-10 改成 ready**：按当时的 master（012 已上线）重跑设计预审 READY、无发现；冷审 8 条（2×P2 跑出来的）都补进了条目：处理函数的渠道参数可选（路径外两个测试只传两个参数）、verify token 不进渠道对象（路径外测试按关键字构造它）、回调先判空 App 密钥（verify_signature 本身不拒绝）并有测试、找渠道经 run_in_threadpool、一批超过 10 个号码整批 401 且缓存清过期项、import 行注释不写 vault、真库读 verify token 的 integration 测试、签名不过时断言什么都没写。
  - **开启 013 之前（Kelvin）**：013 起验签与 GET 校验改用库里的 App 密钥与 verify token，此前库里这两项从没被用过；库里的值若与 Meta 上的不一致，Demo 的入站会全部回 401。先在 Demo 后端容器里核对库里解密出的 app_secret、verify_token 与 `.env` 里 `WHATSAPP_APP_SECRET`、`WHATSAPP_VERIFY_TOKEN` 的 sha256 前 16 位一致（会话的权限不允许在容器里解密凭据，2026-12-10 没能代做）。
  - **013 上线之后**：用真手机给 demo 号发一条，看到正在输入与回复；触发一次延时推送看能到；CRM 收到送达与已读状态；Meta 后台对回调重新点一次 Verify，返回成功。
  - 登记时定的做法：渠道在一轮对话里不靠每个函数传参，而是放进 resolve 的「本轮渠道」（上下文变量，与 outbox、notify 已有的按轮上下文同一做法）；
    回调处理每条消息时设好它，回复、工具里的上传自动用收到消息的渠道。草案写的「所有发送调用方传渠道」要改二十多个测试文件，超出一个任务 12 个路径的上限。
  - GET 校验改为与本实例任一 Meta App 的 verify token 比对（设计第 5.2 节没写 GET，登记时定）。
- [x] **CHAT-029 CRM 的回复与推送只走接手方式为 CRM 收件箱的渠道；删过渡用法**（Worker，2026-12-10 登记为 blocked，同日改成 ready 排队；设计草案 CHAT-013 的后一半；PR #60）
  - Kelvin 2026-12-10 定：CRM 的回复从哪个号码发出由 chatbot 自己决定，CRM 不改。登记时按当天批准的 DESIGN_CRM_LINK 第 6.4 节对齐：
    不加实例级配置，判据是「渠道生效的接手方式是 CRM 收件箱」——推送只推这样的渠道，回复从本实例唯一一个这样的渠道发出（Demo 上就是 demo 号），没有或不止一个就拒绝。
    部署不需要改环境配置。规则撑到 DESIGN_CRM_LINK 第 9 节第 5 步删掉 `/internal/crm/send` 为止。
  - 导演台的两处发送在 015 之前也从这个渠道发出。
- [x] **CHAT-014 顾客记录、去重、限额与文件按渠道分开**（Worker，2026-12-10 登记为 blocked，同日改成 ready 排队；PR #63）
  - 2026-12-10 改成 ready + depends_on 029，排在当前计划 029 之后：029 合并部署、自动收尾后自动开始，不再等运营者的 PR。渠道取 013 的「本轮渠道」，调用方不改签名；没有本轮渠道的入口暂时落到行业演示渠道（015 删）。
  - 草案的 CHAT-016 取消：「服务一侧改传渠道」因为渠道走上下文已不需要，剩下的文件（doc_store）按渠道分开并入 014，删过渡封装并入 015。草案里依赖 016 的任务（017、018、020、022）登记时改为依赖 015。
  - **Kelvin 要做（014 部署后立刻）**：部署的健康检查一变绿，就在 Demo 的 backend 容器里运行一次 `python -m app.tasks.migrate_redis_layout`，看报告里搬了几个、跳过几个。
    部署前先在导演台确认没有正被人接手的对话。没跑之前：老访客像新访客一样从菜单开始；正被接手的对话机器人会抢着回；CRM 交还会答「没在接手」；
    空档里又发过消息的访客，旧记录会被跳过（报告里能看到）。所以空档越短越好。
  - 014 之后 Demo 的每日上限取渠道表里的值（seed 时写入），`.env` 里的 `WHATSAPP_DAILY_MSG_LIMIT` 对 Demo 不再起作用；要改用运营命令改渠道。
  - 登记冷审后 029 的交还改为：取不到 CRM 收件箱渠道时回 503、不交还（原写「照旧交还」，015 删过渡用法后做不到）。
- [ ] **CHAT-015 网页聊天、导演台、自动演示与演示数据都在行业演示渠道里运行**（Worker，2026-12-10 登记为 blocked）
  - 014 合并部署、迁移命令跑过之后由运营者的 PR 改成 ready。导演台的两处发送改为从行业演示渠道发出（与 029 在 Demo 上是同一个号码）。
  - 导演台按对话各自的渠道展示，等审计表有渠道列（017）之后再说。
- [ ] **CHAT-018 白名单接进回调**（Worker，2026-12-11 登记为 ready）
  - 登记时的调整：草案的 018 是白名单与管理指令两件事、019 把两件都接进回调。白名单只是一个纯函数加回调里一处判断，合成 018 一次做完；
    管理指令（`#list`、`#hold`、`#bot`）留在 019，改为排在 020 之后：`#hold` 要挂起 30 天，现有的接手标记只有 24 小时空闲到期，先做就得往马上要被 020 换掉的地方加字段。
  - 名单外的顾客连 CRM 也不推（草案只写了「不写历史、不改状态」）：照 aichat「完全留给同事」的意思定。行业演示渠道是 everyone，Demo 不受影响。
- [ ] **CHAT-022 共存号同步数据落盘与清理**（Worker，2026-12-11 登记为 ready）
  - 登记时的调整：不依赖 015（只用到渠道主键）；依赖 018 只因为新包 `app/channels` 由它建。
  - 线上什么时候开始写文件：023 把它接进回调之后。生产实例的数据卷与每天跑一次清理由 025 排。
  - 初次同步之后，同事在手机 App 里增改联系人还会继续推联系人变更，文件会一直增加；登记 023、025 时按这个估。
  - 租户停用后 30 天内删除没有在这里做：`tenant` 表没有「何时停用」的列。阶段 1a 写生产实例的数据说明时一起定。
- [ ] **CHAT-024 WhatsApp 号码接入的 Graph 请求**（Worker，2026-12-11 登记为 ready）
  - 草案的 024 连请求、服务层、命令一起做，预审判断过大，登记时拆成 024（只有请求，不碰库）与 030（服务层与命令）。
  - Graph 版本用 aichat 接入脚本的 v26.0，只在这个新模块里；现有发送用的还是 `services/whatsapp.py` 的 v20.0，要不要升是另一件事。
- [ ] **CHAT-030 接入 WhatsApp 号码的运营命令**（Worker，2026-12-11 登记为 ready；草案 CHAT-024 的后一半，编号接在 029 之后）
  - 草案的三步里：订阅从换令牌里拆成单独一条命令，失败了可以重试；触发同步（`channel sync`）改随 023 交付——Meta 每种同步只给一次，回调还没接上时触发，数据会丢、只能重新接入。
    登记 023 时要把 `tenancy/cli.py`、`tenancy/service.py` 与它们的测试加进路径；超时要说「结果不明，先看有没有收到数据，不要马上重试」。
  - **023 上线、且实例收得到 Meta 回调之前，不要给要保留历史的真实号码走 Embedded Signup**：接入后只有 24 小时可以触发同步，错过只能先解除接入再重来。生产实例在阶段 0 没有公网入口，同样收不到。
  - 依赖 018：运行时要到 018 才看渠道的回答范围，没有它，新接上的号码会回答所有人。
  - 冷审指出的做法写死在条目里：不在数据库事务里等人输入或等 Graph（017 之后审计表有指向租户与渠道的外键，锁住那两行会让所有顾客的回复停住）；写渠道之前向 Meta 核对号码在这个 WABA 名下（填错了没有命令能改）。
- [ ] **CHAT-017 审计表加租户、渠道与顾客列**（Worker，2026-12-11 登记为 blocked）
  - 两个前置条件满足后由运营者的 PR 改成 ready、移进当前计划：
    1. 015 合并部署（它又等 014 的迁移命令跑过）。
    2. 会话改 `deploy/rehearse.sh`：现在靠 `audit.py` 的运行时建表造出「Demo 库原来的样子」，017 去掉它之后要改成执行迁移 0001 里的建表语句，否则 `integration` 必红。
  - 登记时定的做法：三列都可空，因为上一版代码不写它们，切换前后与回滚时都要还能插入。迁移跑完到容器切换之间的几秒里旧容器写的行没有渠道，留空；020 的迁移再补一次同样的归属。

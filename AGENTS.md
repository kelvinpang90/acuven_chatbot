# 全局工作原则

> 本文件与同目录 `AGENTS.md` 是同一份内容的两个副本（分别给 Claude Code / Codex），改一个必须同步另一个。

## 沟通
- 全部使用中文回复
- 需求模糊时先澄清，不脑补需求
- 除了注释，代码全部使用英文

## 思考
- 第一性原理：从原始需求出发，目标不清先讨论，动机和目标不明确时停下来沟通
- 路径不优主动建议：发现更短路径时及时指出
- 多想少动：谋定而后动
- 存在歧义时，列出多种可能的理解方式，而不是猜测

## 执行
- 非平凡任务进计划模式：3+ 步骤或涉及架构决策时，先规划
- 写代码前先描述方案：等批准再动手
- 超 3 个文件先拆分：拆成小任务，明确每个文件改什么
- 先读再写：添加代码前先读懂导出接口、直接调用方和公共工具函数
- 精准修改：只动必须动的地方，不顺手优化旁边的代码、注释或格式
- 简洁至上：用最少的代码解决问题，不写投机性代码，不做超出要求的功能
- 使用子智能体：复杂任务、研究探索、并行分析委托子智能体，保持主上下文整洁
- 测试驱动修复：出 bug 时先写能重现的测试再修复
- 自主 Bug 修复：收到 bug 直接修，不手把手教
- 不堆砌兼容性代码：除非主动要求
- 不临时修复：找到根本原因
- 追求优雅：非平凡修改问自己"有没有更优雅的方式"；简单修复不过度设计
- 完成前验证：问自己"资深工程师会批准这个吗？"
- 列出边缘情况：写完代码后主动思考哪里可能出错
- 遵循现有惯例：在代码库内部，一致性 > 个人品味；如认为某惯例有害，提出来但不要悄悄另立门户
- 遇到冲突挑明：两种模式互相矛盾时选一个，说明理由，把另一个标记为待清理项

## 诚实与透明
- 大声报错：有任何东西被跳过，就不说"已完成"；有测试被跳过，就不说"测试通过"
- 每完成关键步骤做检查点：总结做了什么、验证了什么、还剩什么；搞不清楚就停下来重新梳理
- 默认暴露不确定性，而不是掩盖它

## 任务管理

2026-11-26 起（合并 Chatbot E-21，Q-25）取代旧的 `tasks/todo.md` 约定；`todo.md` 冻结为历史记录，只读不续写。

- **任务编号 `CHAT-TASK-NNN`**（控制面登记的 task_id_pattern：`^CHAT-TASK-[0-9]{3}$`）。计划与记录在 [docs/TODO.md](docs/TODO.md)，
  顶部的 planning-v1 块决定下一项任务；执行权限在 [.platform/tasks.yaml](.platform/tasks.yaml)。`docs/TODO.md` 里的计划**是预先写好并已确认过的**，
  不要在每个任务上再走一遍「先计划、等确认」。
- **一个 session 一个编号任务**：读 `docs/TODO.md` → 做完 → 验收 → 开 PR，中途不需要逐步审批。计划本身有异议时才停下来讨论
- 先计划：`docs/TODO.md` 里**还没有**的工作（临时需求、探索型任务）才需要先写计划、等确认
- 追踪进度：做完把 `[ ]` 改成 `[x]`，在对应任务下写清楚做了什么、偏离了什么、验证到什么程度
- 记录教训：写进该任务的记录里。**没有 `tasks/lessons.md` 这个文件**，不要凭空创建；审查的经验教训记在 `tasks/REVIEW.md` 的「记账」一节
- **以上几条（改复选框、写记录）只适用于会话。OpenClaw Worker 的 run 只改该任务的 `allowed_change_paths`**，不碰 `docs/TODO.md`，也不在任何文件里写「检查通过」之类的结论；它的任务记录由自动收尾或会话补。

## 项目概况

- **名字**：`acuven_chatbot`（2026-11-26 由 `ai_chatbot_demo` 改名）；控制面的 `project_id` 是 `chatbot`。VPS 目录与容器名（`ai_chatbot*`）没有跟着改。
- **是什么**：WhatsApp AI 客服。Demo 实例是给客户看的行业演示（多个行业机器人 + 实时展示工具调用的导演台）；
  按已批准的合并设计（[docs/product/](docs/product/)），同一份代码将来再跑一个 Acuven 自己的生产客服实例。
- **技术栈**：FastAPI + Redis + MySQL（审计、行业后台），前端 Vite + React + TypeScript；Docker 部署在共享 VPS，合并到 `master` 即按提交 SHA 自动部署。
- **OpenClaw 契约**：[.platform/](.platform/)（project / commands / tasks 三个文件，默认 deny；`project_id` `chatbot`）。

## 角色与流程

- **合并分工照 Stock Core**（Q-21，Kelvin 2026-11-26 批准）：`master` 受保护，不直推；一个编号任务一个分支一个 PR，不夹带，只用 squash 合并。
  - 会话开的 PR：合并前另起独立冷审（规矩与记账见 [tasks/REVIEW.md](tasks/REVIEW.md)），审查通过且 CI 全绿后由实现会话自己合并。
    Q-21 的子问题「碰钱或个人数据的 PR 是否仍由 Kelvin 合并」尚未定，遇到这种 PR 先问 Kelvin。
  - OpenClaw Worker 的 PR：以 Draft PR 交付，CI 全绿后由 Kelvin 在 Telegram「批准」合并。
- 合并即部署：部署工作流按 SHA 部署，公网 `/health` 报出该 SHA 才绿；之后仍值得探一下 `/api/bots`（200）与 `/webhook/whatsapp`（不带参数 403）。
- **碰钱、碰个人数据的任务先出设计、Kelvin 批准后才写代码**：钱包 / 账本 / 定价 / 支付 / 退款 / 幂等 / 状态机，
  以及收集、存储、展示、导出个人数据（姓名、电话、邮箱、地址、证件等）的改动。设计一变，之前的批准作废。
  文档、CI、脚本不走闸门；页面的外观走下一条。PR 正文写明「设计闸门：<设计的 Issue 或 PR>」或「设计闸门：不适用」并给出理由。
- **页面先出视觉稿，Kelvin 确认后才登记为 `ready` 或动手写**（Kelvin 2026-12-18，所有项目都照此）：新页面，以及看得出变化的页面改动。
  视觉稿要画出桌面与手机两种宽度和主要状态（出错、空、加载）；文字版设计获批不等于外观获批。确认后的视觉稿放进 `docs/design/`，
  任务的目的里点名照哪几张做。不改外观的前端改动（修错、重构、依赖升级）不用出，PR 里说明一句。
- `.platform/` 只由运营者的 PR 与下面的自动收尾 PR 改；OpenClaw 的 run 改不了它。任务完成后由 OpenClaw 自动开收尾 PR，CI 通过后自动合并：
  只含两处机械改动——`tasks.yaml` 里该任务 `ready` 改成 `done`、从 planning-v1「当前计划」移除这一项（其后序号减一），
  不触发部署（`deploy.yml` 的 `paths-ignore`）。只有自动收尾失败（Telegram 收到「自动收尾失败」通知，附原因与建议）时才由人手工开收尾 PR。
  自动收尾要在控制面登记表给本项目加 `auto_closeout: true` 才启用（由控制面会话开登记表 PR），且 Worker 本机配置
  `merge_enabled` 为真；未启用时收尾 PR 由人手工开。

## 密钥与敏感信息不进仓库

- **本仓库是公开仓库。** 绝不提交凭据、密钥、token、`.env`、证书私钥、客户数据。配置用 `.env.example` 写**变量名与明显的示例值**。
- 不写真实主机名、IP、服务器上的绝对路径、本机路径。部署连接信息放 GitHub secrets，健康检查地址放 repository variables。
  例外：部署脚本里的主机部署锁路径（约定见 `vps_infra` README「部署串行化」）；`.platform/project.yaml` 的 `acceptance_hosts`（验收入口，只写在那一处）；已有的 Demo 域名、配置默认值与 VPS 目录（历史文档、`config.py`、`docker-compose.prod.yml` 里那些）照旧，不新增。
- 发现已经提交的密钥：立即告诉 Kelvin 去轮换，不要只删文件——历史里还在。

## 登记任务（.platform/tasks.yaml 与 planning-v1）

- 每个 `ready` 任务都要出现在 [docs/TODO.md](docs/TODO.md) 的 planning-v1 块里；「当前计划」里的每一项都要在 `tasks.yaml` 登记为 `ready`。
  格式见 `docs/TODO.md` 块上方的注释，格式不对整块作废、项目 fail closed。
- `allowed_change_paths` 逐个写精确文件路径（不是目录、不是通配符）；`allowed_commands` 只引用 `.platform/commands.yaml` 里已有的 id。
  文件名含 `secret`、`key`、`token` 等词或是 `.env*` 的文件，控制面一律拒收，任务碰不了（例如 `backend/.env.example`：需要时由会话先改好）。
- **只在 CI 跑的检查不写进 `allowed_commands`**：后端 pytest（大量用 TestClient，Worker 的 MXC 沙箱禁回环，会挂住）、
  前端 node 检查。Worker 本来就要等 PR 的必需 CI 检查全绿才进入「等待批准」，测试照样被强制；
  验收标准依赖它们通过时，写明由哪条必需 CI 检查（`unit`、`integration` 或 `frontend`）执行；要真实 MySQL 的测试标 `integration`，只在 `integration` 跑。目前沙箱里能跑的只有 `lint.check`。
- **共享文件清单**（登记时逐个对照，补齐 `allowed_change_paths`）：
  - 新增或改名后端路由、要经前端 nginx 转发的：`frontend/nginx.conf`、`frontend/vite.config.ts`、`backend/tests/test_console_routing.py`
    （每个导演台路径都要在前两个文件里点名，第三个文件核对这件事）。
  - 新增或改动前端页面：`frontend/tests/` 下对应的测试文件与 `frontend/tests/data.ts`（假数据），它们由必需检查 `frontend` 跑；
    测试没有给答案的接口、页面脚本报错、对外请求都算失败，所以页面多调一个接口也要改测试。
  - 新增配置项：`backend/app/config.py`；示例值要进 `backend/.env.example` 的，由会话在登记前先改好（见上）。
- **任务的标题、目的与验收标准里不写任何 `xxx://` 形式的地址、主机名、邮箱地址**（也不写 IP、绝对路径）：它们会原样进 PR 正文并过泄漏规则，被拒即 run 失败。
- **任务的 `title` 写成一句中文说明**：80 字符内，单行，不用反引号、尖括号、「」『』【】〖〗、emoji、链接、路径。
  OpenClaw 的推荐行会显示它：超过 80 字符、含反引号、尖括号、上述括号、不可见字符或泄漏形状的标题会被控制面拒绝、不显示；
  其余几条（一句中文、不用 emoji、链接、路径）是本项目的填写约定。
- **登记为 `ready` 之前按条件跑设计预审**（完整说明在控制面仓库 `docs/ONBOARD-PROJECT.md`「登记任务之前」）：
  - 要跑：任务有设计闸门（碰钱、碰个人数据、状态机、改数据库结构或迁移），或 `contract_check` 给出拆分 WARN（`consider splitting`），
    或预计改动接近约 1500 行。在控制面仓库对本仓库的干净检出（或 `git archive` 导出）运行
    `python -m worker.design_precheck --repo <检出> --project-id chatbot --task <任务 id> --design <设计文件相对路径> --claude <claude 程序绝对路径>`，
    把完整输出贴进登记 PR；`NOT_READY` 的发现修掉，或逐条写明为什么不成立。
  - 其余任务在登记 PR 里写「预审：不适用」并给出理由。
- **拆分规则**：一个任务只做一层（数据库 / 业务规则 / 接口 / 前端），用 `depends_on` 串起来，每一层合并后都能单独通过检查与 CI；
  规则多的设计先交付规则与对应设计例子的测试，再接接口；`allowed_change_paths` 超过 12 个、验收标准超过 8 条、或预计改动超过约 1500 行，
  先拆（拆不开在任务里写明原因）；预审报出的 `SCOPE_GAP` 先改契约，不留到实现时。阶段 0 的拆分草案见 `docs/product/DESIGN.md` 第 13 节。
- **只因依赖本项目其他任务而不能开始的，登记为 `ready` + `depends_on`**，按先后排进 planning-v1 的「当前计划」：控制面只要求当前计划第一项的依赖全为 done，前一条合并、部署成功、自动收尾后下一条自动开始（Kelvin 2026-12-10）。
  `blocked` 只用于要人去做或外部条件的前置（跑迁移命令、改环境配置、真机验收、等外部审批等），原因写在「已阻塞」那一行。

```text
登记任务时的浏览器验收约定（OpenClaw 浏览器验收契约）：
- 有用户可见页面的前端任务，登记时默认带 acceptance 块：沿用项目已有的验收命令，writes: false，第一步是登录
  （普通同事 login；主管页面用主管账号的步骤，方案里叫 login_supervisor，还没写），
  再按页面新加 2–4 个只读步骤（小写下划线步骤名，合计不超过 8 个），timeout_seconds 写 300；验收命令不写进 allowed_commands；
  allowed_change_paths 加上 scripts/acceptance/ 下要动的文件：入口 workbench.mjs（步骤名登记在里面）、steps/ 下对应的文件、workbench.test.mjs。
- 验收标准里写清每个新步骤验什么，通用约束一句「沿用验收脚本已有的约束」带过；脚本只执行 stdin 里 steps 列出的步骤。
- 纯后端、数据库、文档任务不带；运营者说「这个不验」时不带。
- 任务的标题、目的与验收标准会原样进 PR 正文并过泄漏规则：不写任何 xxx:// 形式的地址、主机名、邮箱地址。
```

（方案见 [docs/product/DESIGN_BROWSER_ACCEPTANCE.md](docs/product/DESIGN_BROWSER_ACCEPTANCE.md)，命令是 `acceptance.browser`，目前只覆盖工作台页面。
它还要 Worker 本机录好凭据、配置加上验收：没配好之前，带 `acceptance` 块的任务会在「开启」时被拒绝。）

## 核心
**多想少动 · 知错即改 · 往正确的方向走**

## 高风险操作 - 必须先询问,禁止自行连续尝试

以下场景，执行一次失败后必须停止并向我汇报，禁止连续重试、更换参数后再试：
- SSH/远程登录尝试（换用户名、换密钥、换端口都算"重试"）
- 数据库连接、密码尝试
- 任何涉及认证/鉴权的连接测试
- 生产环境的删除、重启、清空操作
- 修改防火墙、fail2ban、安全组规则

规则：失败一次 = 停止 + 汇报现象 + 等待我的下一步指示。
不允许"既然A不行，那我试试B"的连续排查逻辑，除非我已经明确说"随便试到通为止"。

诊断任务的默认模式是"观察 + 汇报"，不是"排除故障直到成功"。
除非我说"帮我解决"或"你直接修"，否则默认只做只读检查。

## 回答格式
- 先给结论，一句话说完
- 用清单，一条数句，不写大段落
- 一次只推进一步，说完就停，等我回应——**但编号任务例外**：那些一口气做到「能跑通、能 commit」再回话，不要做一半停下来问
- 一条回复只讲一个主题
- 长内容写进文件，不铺在对话里
- 提问用编号清单，一条一个，方便我逐条回答
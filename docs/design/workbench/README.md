# 工作台的视觉稿

- 登录页与改密码页：Kelvin 2026-12-18 确认深浅两套主题、英文文案、AI Chatbot 的新标记；同日定：第一次打开固定用白色。
- 对话列表与详情（`inbox-*`、`chat-*`、`template-*`）：Kelvin 2026-12-20 确认。规则见「对话列表与详情」一节。
- 工作台分配（`assign-*`、`transfer-*`、`alerts-*`）：Kelvin 2026-12-20 确认。规则见「工作台分配」一节。
- 主管的设置页（`settings-*`、`groups-*`、`topics-*`）：Kelvin 2026-12-20 确认。规则见「主管的设置页」一节。
- 从 CRM 进入（`crm-*`）：Kelvin 2026-12-20 确认。规则见「从 CRM 进入」一节。
- 对话里看原件（`media-*`）：Kelvin 2026-12-25 确认。规则见「对话里看原件」一节。
- AI 资料（`ai-*`）：Kelvin 2026-12-30 确认。规则见最后一节「AI 资料」。

本目录只管外观与文案。流程、接口与安全规则以 [DESIGN_WORKBENCH.md](../../product/DESIGN_WORKBENCH.md) 和登记的任务为准。

| 文件 | 内容 |
| --- | --- |
| `boards/*.html` | 228 张画板，断网也能用浏览器打开；点右上角的太阳或月亮切换主题，地址后加 `#dark` 直接看黑色 |
| `colors.css` | 两套主题的颜色，变量名 `--wb-*`；前端照抄变量名与取值。公司标记的四个渐变色不随主题变，留在标记的 SVG 里 |
| `inbox.css` | 对话列表与详情的画板共用的样式，只用 `colors.css` 的变量，没有新颜色 |
| `assign.css` | 工作台分配的画板另加的样式，接在 `inbox.css` 后面，没有新颜色 |
| `settings.css` | 主管设置页的画板另加的样式，接在 `assign.css` 后面，没有新颜色 |
| `media.css` | 看原件的画板另加的样式，接在 `inbox.css` 后面，没有新颜色 |
| `ai.css` | AI 资料的画板另加的样式，接在 `settings.css` 后面，没有新颜色 |
| `samples/*.svg` | 看原件的画板里用的示例图，都是画的，不是真照片；前端不用 |
| [COPY.md](COPY.md) | 登录、改密码与页头的文案，英文与中文 |
| [COPY-INBOX.md](COPY-INBOX.md) | 对话列表、详情、回复与发模板的文案，英文与中文 |
| [COPY-ASSIGN.md](COPY-ASSIGN.md) | 上线状态、排队、接手、转出与指定、分配记录、提醒的文案，英文与中文 |
| [COPY-SETTINGS.md](COPY-SETTINGS.md) | 主管设置页的文案，英文与中文 |
| [COPY-CRM.md](COPY-CRM.md) | 从 CRM 进入、换账号、对话看不到了的文案，英文与中文 |
| [COPY-MEDIA.md](COPY-MEDIA.md) | 对话里看照片、语音、视频、文件的文案，英文与中文 |
| [COPY-AI.md](COPY-AI.md) | AI 资料的文案，英文与中文 |
| `reference/*.png` | 登录页的四张截图（桌面、手机 × 白、黑） |

## 画板

| 画板 | 画的是什么 |
| --- | --- |
| `login-desktop`、`login-phone` | 登录 |
| `login-desktop-zh`、`login-phone-zh` | 登录，切换成中文 |
| `login-wrong-phone` | 登录：信息不对 |
| `first-password-desktop`、`first-password-phone` | 临时密码登录后，必须先设置新密码 |
| `password-desktop`、`password-phone` | 自己改密码 |
| `state-loading`、`state-off`、`state-offline` | 正在读取、这里没有开工作台、连不上 |
| `state-signing-in`、`state-locked`、`state-crowded`、`state-signed-out` | 登录：等待中、试错太多次、登录的人太多、登录已失效 |
| `state-password-rules`、`state-password-wrong`、`state-password-unsure` | 改密码：不合规则、当前密码不对、不确定有没有改成 |
| `state-password-changed`、`state-sign-out-failed` | 登录之后：密码已改、没能确认退出；对话列表做好之后只看提示的字与颜色，外框照 `inbox-*` |
| `marks` | 两个标记的大图与小尺寸，不是页面 |

## 照着做时的规则

- **主题**：第一次打开一律白色，不看设备的深浅色设置；用户切换后记住。按钮上画的是换过去的那一套：白色时是月亮，黑色时是太阳。滚动条、输入框这些浏览器自己画的东西跟着所选主题走。
- **宽度**：1000 像素起用桌面的左右两栏，再窄用手机的单栏，内容最宽 420 像素、居中。手机单栏里只有登录页带那条简短的示例对话。屏幕矮时整页滚动，不裁内容。
- **长用户名**：登录之后的页头一行放不下时，改密码与退出两个按钮换到下一行；用户名自己占满一行还放不下，才用省略号截短，完整的放在 `title` 里。角色与按钮的字不截、不折行。
- **外框**：`state-loading`、`state-off`、`state-offline` 在任何宽度都是居中的一张卡片。其余 `state-*` 只看卡片里的内容和提示，外框照同一页的桌面与手机画板。
- **提示的颜色**：出错（红）用于 `wrong`、`locked`、`in_fail`、`not_saved`、`not_out`；提醒（黄）用于 `crowded`、`expired`、`unsure`、`other_tab`、`out_tab`；成功（绿）只用于 `changed`。某一项填得不对，写在那一项下面，用 `--wb-error`。
- **动的东西**：电路线上的光流动，小圆点慢慢闪；系统设了减少动态效果时都停。
- **读屏**：标记、电路线、示例对话都是装饰，对读屏隐藏。
- **不在文案表里的字**：AI Chatbot、Acuven Technology、English、中文是名字，两种语言都照写，不翻译。
- **字体与图片**：用系统自带字体；标记是内联 SVG。不向别的网站要任何东西。
- **标记**：Acuven Technology 的标记照官网图标描成矢量；白底上右边那一笔调深了（`--wb-brand-stroke`）。AI Chatbot 的标记是新画的。
- 画板里的 `demo-shop`、`meiling` 与密码框里的圆点都是示例；画板的按钮除了切换主题，点了没有反应。

## 对话列表与详情

### 画板

| 画板 | 画的是什么 |
| --- | --- |
| `inbox-desktop`、`inbox-desktop-zh` | 桌面：列表与打开的对话，在我名下，正在写回复；后一张是中文 |
| `inbox-none`、`inbox-empty`、`inbox-loading`、`inbox-failed` | 桌面：还没打开对话、一段对话都没有、正在读取、列表读不出 |
| `inbox-lost` | 桌面：开着页面时连接断了 |
| `inbox-phone`、`inbox-phone-zh`、`inbox-filter-empty-phone` | 手机：列表、中文、筛选之后没有 |
| `inbox-phone-menu` | 手机：账号菜单（语言、主题、改密码、退出） |
| `chat-phone`、`chat-phone-zh` | 手机：打开的对话 |
| `chat-ai`、`chat-waiting`、`chat-waiting-phone` | AI 在回答、顾客在等人工：回复就接手 |
| `chat-other`、`chat-phone-app` | 在同事名下，我不能回；同事在手机 App 上回过的 |
| `chat-closed`、`chat-closed-phone` | 超过 24 小时，只能发模板 |
| `chat-unsent`、`chat-taken` | 自己没送成的三种；被同事先接了，写好的字还在 |
| `chat-handing-back`、`chat-handed-back`、`chat-handback-failed` | 交还：进行中、已交还、没交还成 |
| `chat-failed`、`chat-gone` | 对话读不出、开着的对话看不到了 |
| `template-desktop`、`template-phone`、`template-none` | 选模板、填空、预览；手机上的；这个号码没有模板 |

画板里的号码、姓名、对话都是编的。

### 照着做时的规则

- **版面**：1000 像素起左右两栏（列表 372 像素），再窄是两级：先列表，点开一段盖过列表，左上角有返回键。整页等于屏幕高，只有列表与消息各自在里面滚动。
- **页头**：桌面照旧（用户名、角色、语言、主题、改密码、退出）；窄屏只留标记与账号按钮，其余收进账号菜单。窄屏打开一段对话时，上面是对话的页头，没有产品页头。
  前面「长用户名」那条「放不下时两个按钮换到下一行」只在 1000 像素起还用得着；账号按钮上的用户名放不下用省略号截短，完整的放在 `title` 里。
- **整页的提示**：密码已改、没能确认退出、连接断了，都是页头下面一整条（`inbox-lost`），颜色照各自的种类。
- **列表的一行**：号码、时间、标签、组名；没有顾客姓名，也没有最后一句话（接口不给）。只有一个号码时不显示号码筛选。
- **标签与对话页头**按这个次序取第一条合的。「我」是名下同事的用户名等于登录的人。

  | 情形（接口的摘要） | 标签 | 对话页头 |
  | --- | --- | --- |
  | `state` 是 `ai` | `t_ai`，蓝框 | `s_ai` |
  | 名下是我 | `t_you`，蓝底 | `s_you` |
  | 名下是别人 | `t_who`，灰框 | `s_who` |
  | `state` 是 `requested` | `waiting`，黄底 | `s_wait`，时刻取 `since` |
  | `phone_touched` 为真，或 `via` 是 `phone_app` | `t_phone`，灰框 | `t_phone` |
  | 其它 | `t_team`，灰框 | `t_team` |

- **号码**：全是数字的前面加 `+`，不是的（顾客隐藏了号码时是一串编号）原样显示。
- **时刻**：按浏览器所在时区。英文 `2:05 pm`，中文 `下午 2:05`，都是十二小时制。列表里今天的写时刻，更早的写日期（`Dec 16`、`12月16日`）；
  消息按天分段，今天写 `today`，更早的写 `Wednesday, Dec 16`、`12月16日 星期三`。填进句子的 `{time}` 不是今天的，日期写在前面：`Dec 16, 2:05 pm`、`12月16日 下午 2:05`；
  `until` 与 `until_today` 自己带了「明天」「今天」，只填时刻。
- **消息**：顾客在左，白底描边，只写时刻；AI 在右，深蓝；人在右，浅蓝，写谁发的。有同事编号的写用户名，是我写 `by_you`；`source` 是 `human` 而没有同事的写 `by_phone`（导演台的人工回复也这样记，分不出来，有意接受）；
  `source` 是 `crm_agent` 的照人的样子，不写是谁。正文照原样显示，保留换行，不解释成格式、链接或 HTML。
- **回复框**：没有单独的「接手」按钮（开了自动分配的对话例外，见「工作台分配」），直接回复就接手，框上先说清楚。不开分配的渠道回复后没有名下同事，`take_ai`、`take_wait` 说「归你」不准，有意接受。名下是别人而我不是主管时，没有回复框，只有一句 `others`。窗口关了，框还在但禁用，主按钮换成发模板。
- **没送成的**：虚线框，排在消息里按时刻该在的位置，时刻写在说明前面（`2:21 pm · Not sent.`；画板上没有画时刻，设计 D-31 要求带上）。
- **交还**：按下就交还，不再问一遍；结果写在回复框上面。
- **弹出的**（账号菜单、选模板）：桌面居中，手机贴着底边；Esc、关闭键都能关，焦点不跑到后面去。
- **骨架**（正在读取的灰条）慢慢闪，系统设了减少动态效果时不闪。
- **画板没画、只在文案表里的**：`t_team`、`more`、`older`、`tpl_need`、`until_today`、`too_long`、`no_answer`。`more` 与 `older` 用次要按钮，居中；`tpl_need` 写在那一项下面，用 `--wb-error`；
  `too_long` 照 `chat-handback-failed` 的红提示；`no_answer` 照 `chat-unsent` 里不确定的那一条，后面的按钮是 `resend`。

## 工作台分配

### 画板

| 画板 | 画的是什么 |
| --- | --- |
| `assign-desktop`、`assign-desktop-zh` | 桌面：在线；刚分到我的一段，写明几点前要回；后一张是中文 |
| `assign-phone`、`assign-phone-zh` | 手机：离开状态的列表；在线的列表，中文 |
| `assign-auto-away-phone`、`assign-status-failed-phone` | 手机：系统把我设成了离开；状态没改成 |
| `assign-queue`、`assign-queue-empty-phone` | 只看排队的，等得最久的在最上面；没有人排队 |
| `assign-take`、`assign-take-phone`、`assign-take-lost` | 还没人接：先接手，或直接回复；接手时被同事先接了 |
| `assign-timed-out`、`assign-moved-off` | 正在写的时候：到时被收回；归了别人 |
| `assign-chat-phone`、`assign-actions-phone` | 手机：刚分到我的一段；更多操作 |
| `transfer-desktop`、`transfer-desktop-zh`、`transfer-phone` | 同事转出：选同事；手机上选了离开的同事 |
| `transfer-queue` | 转给一个组 |
| `transfer-loading`、`transfer-failed`、`transfer-nobody-phone`、`transfer-refused` | 名单在读取、读不出、没有别的同事可选、对方的账号刚停用 |
| `transfer-done`、`transfer-done-queue` | 已转给同事；已转给组，在排队 |
| `assign-supervisor` | 主管指定：任何一段都可以，名单里有自己 |
| `alerts-desktop`、`alerts-phone`、`alerts-phone-zh` | 提醒：主管的，手机上同事的，手机上主管的（中文） |
| `alerts-empty`、`alerts-failed` | 没有提醒；提醒读不出 |

画板里的号码、姓名、组名、对话都是编的。

### 照着做时的规则

上面「对话列表与详情」的规则照旧，这里只写多出来的与不同的。

- **不开自动分配时一样都不显示**：列表应答的 `channels` 里没有一个 `assignment_enabled` 为真时，没有上线状态、没有 `queue` 筛选，页面与「对话列表与详情」一节一样。
  单段对话看摘要的 `assigning`：为假的没有接手、转出与指定。提醒的铃铛不受影响，一直在。
- **上线状态**：列表最上面的一行，桌面与手机同一个位置。在线写 `on`、`on_sub` 与按钮 `go_off`；离开写 `off`、`off_sub` 与 `go_on`（主按钮）。
  这一页见过自己在线、后来变成离开、又不是在这一页点的，说明换成 `auto_off`，整行变黄（在另一个标签页点的也这样显示，有意接受）；再点上线就恢复。没改成时这一行下面写 `not_set`，红。
- **标签与对话页头**：上一节那张表里插三处，仍按次序取第一条合的。

  | 情形（接口的摘要） | 插在哪里 | 列表 | 对话页头 |
  | --- | --- | --- | --- |
  | 名下是我，`reply_due_at` 不为空 | 「名下是我」之前 | 标签仍是 `t_you`，组名的位置写 `due`，用 `--wb-warn-text` | `s_due`，用 `--wb-warn-text` |
  | 没有名下同事，`queued_at` 不为空 | 「名下是别人」之后、「`requested`」之前 | 标签 `t_queue`，样子同 `waiting`；组名的位置写 `since` | `s_queue` |

  `since` 与 `s_queue` 的 `{time}` 都取 `queued_at`；组没有名字时，`since` 只写时刻那一半，`s_queue` 退回 `s_wait`。
- **排队筛选**：`queue` 排在筛选的最后。选了它，号码的下拉换成组的下拉（第一项 `queues`，其余是接口给的组），离开它就换回来、号码恢复原来选的。
  次序照后端：这一轮开始得最早的在最上面，也就是顾客等得最久的。一段都没有时写 `empty_q`、`empty_q_sub`。
- **接手**：没有名下同事而 `assigning` 为真时，回复框上面那句话旁边有 `take`；按了就归我，不用先回复。直接回复照样算接手。排队的那句话换成 `take_queue`，别的仍是 `take_ai`、`take_wait`。
  被同事先接了写 `claim_lost`，别的没接成写 `not_taken`，都是红的。
- **写到一半对话不归我了**：写好的字都留着。到时收回后在排队的写 `timed_out`，回到 AI 的（自己主动接手的一轮）写 `timed_out_ai`，框照样能写，发出去就是再接回来；归了别人而我不能回的写 `moved_off`，框只读，按钮是 `copy`。三条都是黄的。
- **转出与指定**：名下是我的，对话页头有 `transfer` 与 `handback`；主管看任何一段 `assigning` 为真的，有 `assign`，能交还的再加 `handback`。手机上这些收进「更多操作」（`acts`），按了从底边弹出。
  弹窗分 `people` 与 `groups` 两栏，先显示 `people`。
  - 同事：在线的在前，再按用户名。同事看到的名单没有自己；主管的有自己，写 `me`；现在名下的那位不列。每人写在线或离开、手上几段（`hand_0`、`hand_1`、`hand_n`）与所在的组；`platform_staff` 为真的名字后面有「Acuven」小标（名字，不翻译）。选了离开的写 `away_warn`，照样能转。
  - 组：写几个人在线（`g_on`、`g_off`），下面写 `to_queue`；`phone_touched` 为真的写 `to_queue_phone`。
  - 没选之前主按钮禁用。成了弹窗关掉，回复框那里写 `moved` 或 `moved_q`（绿）；不成的写在弹窗里。
- **分配记录**：居中的小灰字，按时刻插在消息之间，后面接「 · 」与时刻，时刻不折行。按下表从上往下取第一条合的，其余种类不写；同一轮里「开始」与「手机回复」时刻相同的，是手机先开始的一轮，不写 `e_ask`。

  | 接口的记录 | 写什么 |
  | --- | --- |
  | `round_started`，`actor_kind` 是 `system` | `e_ask` |
  | `menu_sent` | `e_menu` |
  | `group_set` | `e_group`，组取 `to_group` |
  | `queued` | `e_queue`，组取 `to_group`；同一轮、同一时刻刚写了 `e_move_q` 的不再写 |
  | `assigned`，`actor_kind` 是 `auto` | `e_auto` |
  | `assigned`，`reason` 是 `claim` 或 `takeover` | `e_take` |
  | `assigned` 或 `transferred`，`actor_account` 与 `to_account` 是同一人（主管指定给自己） | `e_take` |
  | `assigned`，其它 | `e_assign` |
  | `transferred`，有 `to_account` | `e_move` |
  | `transferred`，有 `to_group` | `e_move_q` |
  | `reclaimed`，`reason` 是 `reply_timeout` | `e_late`，`{who}` 取 `from_account` |
  | 其它 `reclaimed`，与 `unassigned` | `e_off`，`{name}` 取 `from_account`；没有的不写 |
  | `round_ended`，`reason` 是 `handback`；或是 `bot_command` 而 `actor_kind` 是 `admin_number` | `e_back` |
  | `round_ended`，其它（含手机上发 `#bot`，接口不给是谁） | `e_end` |

  `{who}` 取 `actor_account`；`actor_kind` 是 `admin_number` 的写 `admin`。是我的写 `you_s`（句首）或 `you_o`（句中）。填空要的名字接口没给的，这一条不写。
- **提醒**：页头的铃铛，角上是未读数，没有未读就没有数字，超过 99 写 `99+`。桌面从右上弹出，手机贴着底边。一条写一句话与时刻（照填进句子的 `{time}`，不是今天的带日期）：`queue_waiting` 写 `n_queue`，`reply_timeout` 写 `n_timeout`，`reclaimed_from_you` 写 `n_you`，`account_changed` 写 `n_account`。
  没读过的有圆点、底色深一点。点一条就标成已读，有对话的同时打开那段对话。有未读时标题旁有 `read_all`。更早的用上一节的 `more`。
- **中文里填「你」**：两边不留空格。几个组的名字连着写时，英文用逗号加空格，中文用顿号。
- **画板没画、只在文案表里的**：`timed_out_ai`（照 `assign-timed-out`）、`not_taken`、`move_lost`、`not_moved`（红，位置照 `transfer-refused`）、`assigning`、`moving`（主按钮上的字）、`to_queue_phone`、`e_menu`、`e_off`、`e_end`。

## 主管的设置页

### 画板

| 画板 | 画的是什么 |
| --- | --- |
| `settings-desktop`、`settings-desktop-zh` | 桌面：「分配」平时的样子；后一张是中文 |
| `settings-phone`、`settings-phone-end`、`settings-phone-zh` | 手机：「分配」的上半页、下半页；中文 |
| `settings-menu-phone` | 手机：主管从账号菜单进设置 |
| `settings-changed`、`settings-saving-phone`、`settings-saved`、`settings-failed` | 改了还没保存、保存中、保存好了、没保存成 |
| `settings-wrong`、`settings-wrong-phone` | 数填得不对 |
| `settings-no-default`、`settings-group-gone-phone` | 还没有默认组；选的默认组刚被删掉 |
| `settings-leave-phone` | 没保存就要离开 |
| `settings-loading`、`settings-load-failed` | 在读取、读不出（三块都照这两张） |
| `settings-not-lead` | 要改的时候已经不是主管 |
| `groups-desktop`、`groups-desktop-zh`、`groups-phone` | 组，有一个里面没有人 |
| `groups-new`、`groups-new-phone` | 新建组：同名；手机上 |
| `groups-people`、`groups-people-phone` | 选成员：新组建好后自动打开；有一位账号已停用 |
| `groups-delete`、`groups-delete-default`、`groups-delete-topics-phone` | 删组；删不了：它是默认组、还有类别归它 |
| `topics-desktop`、`topics-desktop-zh`、`topics-phone`、`topics-phone-zh` | 类别 |
| `topics-new`、`topics-edit-phone`、`topics-wrong` | 新建、修改、名称只是一个数 |
| `topics-empty`、`topics-full-phone` | 一个类别都没有、满 10 个 |
| `topics-delete`、`topics-order-failed` | 删类别、次序没改成 |

画板里的组、类别、用户名都是编的。

### 照着做时的规则

- **谁看得到**：只有主管。桌面页头把页名换成 `inbox` 与 `set` 两个按钮，现在那一页标 `aria-current`；手机在账号菜单里，语言与主题的下面、改密码的上面。同事的页头与菜单不变，后端允许同事读设置，页面不给入口。
  多了这两个按钮，1180 像素及以下的桌面不显示角色，用户名放不下用省略号截短、完整的放在 `title` 里；这两条只管主管的桌面页头，同事的照「照着做时的规则」。
- **版面**：1000 像素起左边一列（232 像素）选 `p_rules`、`p_groups`、`p_topics`，右边内容最宽 760 像素，只有右边滚动；底边那一条的内容与上面的卡片同宽。再窄是页头（返回键与 `set`）下面一排三个，返回回到对话。每次进来先在 `p_rules`。
- **读取**：每次打开一块都重新读；读取中是骨架，读不出写 `set_bad`、`bad_sub` 与重试。
- **分配**：改了任何一项，底边出现一条：`unsaved`、`discard`、`keep`；改回原样就消失。填得不对的在按保存时标红，写在那一项下面（`range`），底边写 `fix`；`discard` 回到刚读出的样子。
  存好写 `saved`（绿），到下一次改动或离开为止；没成写 `not_kept`（红），改的都留着。
  - 单位与上下限：每人最多几段 1～50 段，多久内要回复 1～60 分钟，多久没动算离开 5～120 分钟，等顾客选类别 30～600 秒。
  - 还没有默认组时下拉写 `r_pick`，下面写 `r_need`（黄），不拦着保存别的；选过之后不能再换回没有。选的组刚被删掉写 `r_gone`（红），另选一个或 `discard` 才能存。
- **没保存就离开**：换一块、回对话、改密码、退出都先问 `leave_h`。关掉标签页由浏览器自己问。
- **组**：一张卡写组名、成员用户名（账号能用的，照接口的次序，英文逗号加空格、中文顿号）、三个按钮；默认组的名字后面有 `g_default`。没有能用的成员写 `g_none`（黄）。一个组都没有写 `g_empty_h`、`g_empty_sub`。没有默认组时，只要组里还有对话就删不了，写 `g_stuck_none`。
  - 新建只填名称，建好后自动打开选成员的弹窗，关掉也行，组已经建好了。
  - 选成员：全部能用的账号，加上已在组里而账号停用的（写 `g_off_acc`，能去掉）；按用户名排；我写 `me`，Acuven 的人有「Acuven」小标。
  - 删除：是默认组、还有类别归它的，不问要不要删，直接说为什么不能（`g_stuck_*`）与去哪里改，两样都是的只说默认组；几个类别的名称之间也用英文逗号加空格、中文顿号；能删的先问 `g_del_h`。没有默认组时说明用 `g_del_sub_no`。
- **类别**：按选单的次序，前面是第几个与上下两个箭头，第一个不能往上、最后一个不能往下。一张卡写名称、说明（没有就不写）、进哪个组。满 10 个写 `t_full`（黄），一个组都没有写 `t_need_group`（黄），这两种 `t_new` 都不能按。
  一个类别都没有写 `t_none_h`，下面写 `t_none_sub`；没有默认组时写 `t_none_sub_no`。
  弹窗里名称与说明右上角是字数（按码点，不算首尾空白），超过上限时字数变红。按下箭头立刻换位置，没存成的换回顾客现在看到的次序，写 `t_not_moved`（红）。
- **弹窗**：桌面居中，手机贴底边；不成的写在弹窗里，填的字都留着。删除与离开的按钮用出错那一组颜色（`--wb-err-*`）。
- **别人刚改过**：要改的那一项已经被删掉，弹窗关掉、重新读这一块，上面写 `gone`（红）。
- **已经不是主管**：照 `settings-not-lead`，页头换成同事的，按钮 `back` 回到对话。
- **画板没画、只在文案表里的**：`gone`（位置照 `topics-order-failed`）、`g_rename_h`（照 `groups-new`，按钮是 `keep`）、`g_bad`（照 `groups-new` 里 `g_taken` 的位置）、`g_mem_gone`（照 `transfer-refused` 的红提示）、`g_stuck_none`（照 `groups-delete-default`）、`g_del_sub_no`、`g_empty_h`、`g_empty_sub`（照 `topics-empty`）、`t_need_group`（照 `topics-full-phone`）、`t_taken`、`t_long`、`t_desc_long`（照 `topics-wrong`）。

## 从 CRM 进入

流程与安全规则见 [DESIGN_CRM_LINK.md](../../product/DESIGN_CRM_LINK.md) 第 6.2、6.3 节与第 15 节。没有新样式、新颜色：卡片照 `state-offline`，其余照对话列表与详情。

### 画板

| 画板 | 画的是什么 |
| --- | --- |
| `crm-opening-phone` | 手机：从 CRM 点过来，正在打开 |
| `crm-switch-desktop`、`crm-switch-desktop-zh`、`crm-switch-phone`、`crm-switching-phone` | 已经登录着别的账号，先问换不换；正在换 |
| `crm-link-desktop`、`crm-link-phone-zh`、`crm-link-signed-in-phone` | 链接进不来；后一张是原来的账号还登录着 |
| `crm-paused-phone` | 失败太多次，暂停登录 |
| `crm-chat-desktop`、`crm-chat-desktop-zh`、`crm-chat-phone` | 进来之后，那段对话已经打开 |
| `crm-chat-phone-zh`、`crm-chat-long-phone` | 手机：页头写着登录的是谁，旁边有交还的按钮；用户名很长时截短 |
| `crm-menu-phone` | 手机：从 CRM 来的账号的账号菜单，没有改密码 |
| `crm-not-opened`、`crm-not-opened-phone` | 进来了，但那段对话看不到 |
| `crm-taken`、`crm-taken-phone-zh` | 正在写的时候对话看不到了 |
| `crm-signed-out-phone`、`crm-signed-out-phone-zh` | 从 CRM 来的账号登录失效 |

画板里的号码、用户名、对话都是编的。

### 照着做时的规则

- **正在打开**：从 CRM 点过来，到进了对话列表或出现别的卡片为止，都是 `crm_open` 这一张；点了 `sw_go` 之后留在原来的卡片上，主按钮写 `sw_going`，两个按钮都禁用。
- **先问换不换**：只有浏览器里登录着的不是链接里那个人时才问，是同一个人不问。卡片写 `sw_h`、`sw_sub`、`sw_care`。`sw_stay` 留在原来的账号，链接作废。
- **进不来**：过期、用过、没有绑定账号、账号停用，都只写 `link_h`、`link_sub`、`link_help`，不说是哪一种。失败太多次写 `pause_h`、`pause_sub`。两张卡片都只有一个按钮：原来有账号登录着写 `link_inbox`，没有写 `link_in`。连不上照 `state-offline`。
- **进来之后**：那段对话直接打开，手机上盖过列表，返回键回到列表。那段对话看不到时停在列表，页头下面一整条黄的写 `not_opened`，到打开任何一段对话或出现另一条整页的提示（`lost` 除外，两条都有时 `lost` 在上）为止。
- **手机上看得到登录的是谁**：从 CRM 来的账号，手机上打开对话时页头最下面多一行 `as_me`，字与上面那一行一样，放不下用省略号截短，完整的放在 `title` 里；页头在就有，读取中、读不出与看不到了时也在。还不知道号码时标题写 `inbox`。这样别人的链接点进来也看得出不是自己的账号（Kelvin 2026-12-20 定）。桌面的页头本来就有用户名，用密码登录的账号不加。
- **从 CRM 来的账号没有密码**：页头与账号菜单都没有改密码，其余不变。登录失效时登录页写 `crm_out`（黄），位置与 `expired` 一样；登录页照旧有公司代号、用户名、密码三项，别的账号还要用。
- **对话看不到了**：顾客换了负责人，那一段从列表消失，正开着的照 `chat-gone`。框里有字时照 `crm-taken`：下面留着框，只读，上面写 `kept_text`，按钮 `copy` 复制全部；到打开另一段或回到列表为止。手机上页头只有返回键、`inbox` 与 `as_me`（从 CRM 来的账号才有）。不管是怎么知道看不到的，都一样。
- 画板上的列表没有上线状态、排队与组：关联了 CRM 的号码不开自动分配。实例上同时有别的号码时，那些照「工作台分配」一节。

## 对话里看原件

存什么、存多久、谁能看，照 [DESIGN_FULL_RECORD.md](../../product/DESIGN_FULL_RECORD.md) 第 4 节。这里只管一条消息带着原件时怎么显示。

### 画板

| 画板 | 画的是什么 |
| --- | --- |
| `media-desktop`、`media-desktop-zh`、`media-phone`、`media-phone-zh` | 顾客发来的照片、语音（正在放）与文件 |
| `media-kinds`、`media-kinds-phone` | AI 发的文件、顾客的视频、同事手机上发的照片、贴图 |
| `media-view`、`media-view-phone` | 点开照片：放大 |
| `media-states`、`media-states-phone`、`media-states-phone-zh` | 看不到原件：已过期、太大、没取到、正在取 |
| `media-trouble`、`media-trouble-phone` | 没有加载出来、浏览器放不了、没有转成文字的语音 |

画板没画、只在文案表里的：`seek`（进度条的读屏名字）、`file`（没有文件名的文件）、`missed_ours`（我们发出去的没取到）。

画板里的号码、文件名、对话都是编的。除了 `media-view` 与 `media-view-phone`，画板特意拉高，一次看得全；实际页面的高度照旧，对话在里面滚动。

### 照着做时的规则

「对话列表与详情」的规则照旧，左右、颜色、时刻与写谁发的都不变，这里只写多出来的。

- **什么时候这样显示**：只看这条消息有没有 `media`。没有的（以前的消息、没有存原件的渠道）照旧显示正文那几个字，连 `[photo]` 这样的标记也照旧。
  `media` 里除了种类、文件名、大小、状态，还有一项 `inline`：能不能在页面里直接显示或播放，由后端看文件开头的字节给出。为否的图片、声音与视频，照文件显示。
- **标记不显示**：有 `media` 时，只去掉正文最开头的一个标记，连同后面的一个空格：`[photo]`、`[video]`、`[voice]`、`[document]`、`[sticker]`。文件再去掉紧接着、与 `media` 里文件名完全相同的那一段；没有文件名或对不上，就只去标记。剩下的是配文，没有就不留空行。
  语音不一样：正文正好是 `[voice]` 就是没有转成文字，否则整段都是转成的文字。
- **照片与视频的小图**：固定一格，宽 264、比例 4:3，气泡窄时跟着缩；图片裁成居中的一块，点开才是整张。视频的小图是它自己的第一帧，读不到就留灰格。还没加载时是同样大小的灰格，对话不会跳。配文在图下面。
- **放大**：桌面是居中的弹窗，手机占满；现有弹窗的外层限宽 600，要一起放宽到 900，手机上外层也要占满高。上面写 `photo` 与时刻（照「填进句子的 `{time}`」那条，昨天以前的带日期）、下载、关闭，下面是配文，保留换行；整张显示，不裁。Esc 与关闭键都能关，关掉后焦点回到那张小图。
- **视频**：在原来的位置播放，开始之后用浏览器自己的控制条，整个画面都显示、不裁；不自动播放。时长读得到才写。
- **语音**：播放条在上，转成的文字在下，中间一条线。进度条能拖，也能用键盘；线看上去细，能点的高度是 44 像素。同一时间只放一条，再点另一条，前一条就停。时长读到之前只写已经放到的时刻。
  顾客发来的、没有转成文字的写 `no_words`；刚到不满 1 分钟的先不写，文字可能还在转。同事从手机发的声音，线与这一行都不写。
- **贴图**：128 像素见方，不要气泡。
- **文件**：整张卡片就是下载按钮。写文件名（太长用省略号截短，完整的放在 `title`）、类型与大小；类型取文件名的后缀，大写，没有后缀写 `file`。没有文件名的，文件的名字也写 `file`；照文件显示的照片、声音、视频与贴图，名字写它的种类，下面只写大小。不在页面里打开，PDF 也一样。
  顾客发来的，卡片下面有 `from_customer`，黄字；我们发出去的没有。点下载时先问一次原件还在不在，读不到就在卡片里写 `not_loaded` 与重试。
- **看不到原件的几种**：同一张卡片，左边是种类的图标，不能点。都用平常的灰字，不用红色：顾客与同事都没做错什么。正在取的图标慢慢闪，系统设了减少动态效果时不闪；取到后自己换成原件，不用刷新；原来停在最底下的，换了以后仍在最底下。往前翻出来的旧消息不会自己更新，重新打开才看得到，有意接受。配文与转成的文字照样显示。贴图也用这张卡片。
- **没有加载出来**（`not_loaded`）：原件在，只是这一次没读到，有重试（COPY.md 的 `retry`）。登录失效时照整页原来的做法，不写这一句。
- **浏览器放不了**（`cant_play`）：较旧的 iPhone 放不了 WhatsApp 的语音。换成有 `download` 的卡片，转成的文字留着。视频也照这样。
  放不了与没读到，浏览器给的错误可能一样，所以出错时先重新请求一次原件：请求不成写 `not_loaded`，请求成了还放不了才写 `cant_play`。
- **读屏**：对话里的小图替代文字留空，按钮读 `open_photo`；放大后的图写配文，没有配文写种类。放大弹窗的名字是它的标题。图标都是装饰。新消息的播报读种类、配文或转成的文字与时刻，不读标记。

## AI 资料

流程、上限与接口照 [DESIGN_SELF_SERVICE_CONTENT.md](../../product/DESIGN_SELF_SERVICE_CONTENT.md)，这里只管外观与文案。

### 画板

| 画板 | 画的是什么 |
| --- | --- |
| `ai-company-desktop`、`ai-company-phone` | 公司；桌面另有中文 |
| `ai-home-phone` | 手机：先是一页目录；另有中文 |
| `ai-start`、`ai-start-phone` | 第一次进来，什么都没有 |
| `ai-unsaved`、`ai-saved`、`ai-saved-elsewhere`、`ai-company-wrong` | 改了没保存、保存好了、存的时候别人刚改过、公司名没填 |
| `ai-products-*`、`ai-product-edit*`、`ai-faq-desktop`、`ai-policies-desktop`、`ai-voice-*` | 商品与改一项、常见问题、规定、说话方式 |
| `ai-product-refused*` | 选了烟、电子烟，放不进来 |
| `ai-limits-*`、`ai-licence*` | Excel 导入以后选限制类别（含没收的行、还没打开的酒）、确认牌照 |
| `ai-upload-*` | 上传、正在整理、读不了的几种 |
| `ai-review-*`、`ai-review-choose*` | 核对 PDF、Word 整理出来的（`-scan` 是 20 页的扫描件或照片）；勾了与草稿矛盾的一条 |
| `ai-excel-*` | Excel 选每一列是什么 |
| `ai-conflicts-*` | 矛盾：两处、两条都对、没有、查不了 |
| `ai-try-*` | 试聊：平时、没开始、在等、没答出来、资料改过、当场改正 |
| `ai-publish-*`、`ai-published` | 发布前看改动、还不能发布、没查过矛盾、发布好了 |
| `ai-versions-*`、`ai-version-view`、`ai-restore` | 版本、看一版、退回 |
| `ai-too-much`、`ai-loading`、`ai-load-failed` | 超过 120 KB、正在读取、读不出来 |

画板里的店名、商品、文件名、用户名都是编的。

### 照着做时的规则

- **谁看得到**：只有主管。功能没开、或资料还归 Acuven 用命令管的（接口 404），主管也没有这一页的入口；开着时变成 404，照 `ai-load-failed` 写 `off_h`、`off_sub`，不给重试。页头多一页，次序是 `inbox`、`ai`、`set`；手机在账号菜单里，排在设置上面。1180 像素及以下的桌面，主管的页头只留标记，不写项目名。
- **版面**：桌面左边一列选哪一块，与设置页同宽。手机先是目录，点进去才是那一块，返回回到目录。目录底边与桌面最上面那条都有 `try` 与 `publish`。
- **最上面一条**：桌面一直在，手机只在目录那一页。写草稿与现在用的是否一样、现在用的是第几版、用了多少、矛盾检查的结果。有矛盾时那个小标可以点，去矛盾那一块。现在用的是没有逐条资料的那种版本（见「版本」）时，这里写 `s_handed`、`s_handed_sub`，草稿填了没有都一样；草稿还空着的，下面照 `ai-start`。
- **`publish` 不能发布时**：颜色变淡，但仍然能按，按了写为什么（`p_no_*`）与去哪里改。草稿的资料与现在用的一样、打开的类别也一样时才真的不能按（`disabled`）。`ai-publish-unchecked` 画的是勾好之后，打开时不勾，没勾时 `p_go` 不能按。现在用的是没有逐条资料的那种版本时，改动名单换成 `p_first`；从没发布过的换成 `p_all_new`。
- **保存**：每一块各自保存，照设置页的底边那一条。商品、问题、规定改一条，按 `done` 只是改了名单，还要按 `save` 才存。`privacy` 每次都写在按钮旁边；有格子填错、还不能存的时候只写 `fix`。问答与规定的弹窗照 `ai-product-edit`：问答用 `fx_q`、`fx_a`，规定用 `po_title`、`po_text`；手机上的常见问题、规定、营业时间照 `ai-products-phone`、`ai-company-phone`。没保存就离开照 `settings-leave-phone`。
- **核对**：默认一条都不勾。提醒下面是「每页几项」：每一页都列，页码照文件里的顺序，数的是这一页整理出来的全部条目，不管哪一块；一项也没有的标黄（`rv_zero`）。Word 没有分页，只写 `rv_total_doc` 与 `rv_tally_doc`，没有格子。编辑或勾选不改这些数。价钱一律标黄。勾与草稿矛盾的那一条，立刻打开 `ai-review-choose`，关掉就是没勾。`k_both` 照 `ai-conflicts-both`。与同一份里另一条矛盾的，`rc_now` 换成 `rc_other`。`rv_wait`、`rv_cant`、`rv_over`、`rv_scan` 写在最上面的提醒那里。出处：PDF 写第几页，Word 写第几段，Excel 只写文件名。
- **试聊**：桌面从右边打开，1280 像素及以下收起左边一列；手机占满。主管扮顾客，自己的话在右边。每句 AI 的回答下面都有 `wrong`。
- **别人刚改过（409）**：只有保存一块时照 `ai-saved-elsewhere`。发布、处理矛盾、放进草稿、退回时，重新读取，原处写 `stale` 或 `stale_live`；勾过的与写了一半的字留着。
- **满了、正忙、当天用完**：红字写在按的那个按钮旁边，填的字与选的文件不清掉；上传的 `u_busy`、`u_one`、`u_day` 是没收文件就拒绝的，写在 `u_pick` 旁边；其余的 `u_*` 照 `ai-upload-failed` 那一行。
- **版本**：交接来的那一版（不一定是第 1 版）写 `ver_import`；退回到它产生的新一版写 `ver_went`。这两种都没有逐条资料，没有「查看」。`ai-version-view` 只给其他的版本用。
- **限制类别**：下拉的次序是 `lim_none`、`lim_health`、`lim_alcohol`、`lim_otc`、`lim_tobacco`、`lim_rx`，加一项时先是 `lim_pick`，没选就按不了 `done`。选了后两种照 `ai-product-refused`，`done` 不能按。选奶粉、保健品写 `lim_health_sub`；选酒或非处方药而没打开写 `lim_off_sub`。名单上只写受限制的类别，不受限制的不写（核对 PDF、Word 那一页例外，都写出来）；还没选、像受限制的用 `.flag`，排在最前面。核对页上 AI 看不出类别的写 `lim_unset`，可以勾。Excel 没有一列对成限制类别时，表格下面写 `x_limit_hint`。
- **`lim_rest`** 不包括像受限制的，按了以后还要按 `save`。`ai-limits-*` 里的绿色与没收的行只在刚导入时出现，离开就没有了。
- **酒与非处方药**：有这类商品才出现那一条。没打开写 `lic_off`，打开了换成 `lic_on` 与 `lic_close`；关掉前照 `ai-restore` 的小弹窗，写 `lic_stop_h`、`lic_stop_sub`。非处方药用 `_otc` 的几句。`lic_go` 要写了牌照、打了勾才能按；没有成功写 `lic_bad`。Acuven 还没开放或已经封锁的，那一条、`lim_off_sub` 与 `p_hint_off` 都换成 `lic_wait`，没有按钮；按 `lic_go` 才发现不允许的（409）也写它，不写 `lic_bad`。已经打开的照写 `lic_on`，仍可以关掉。关掉时现在用的是没有逐条资料的那种版本，说明换成 `lic_stop_handed`。确认牌照以后就算资料没动，最上面也写 `s_diff`，发布的改动名单多一行 `d_lic`。
- **退回没有逐条资料的那种版本**：多写一句 `rs_handed`。
- **英文单数**：数字是 1 时，`items`、`conflicts` 这些换成单数。
- **矛盾**：重查时名单照旧，没动过的可以接着处理。不一样的字标黄；标不出来就不标。
- **只在文案表里的**：没有画的状态，位置照文案表的「出现在哪里」。`p_no_wait`、`p_no_empty`、`p_no_long`、`p_no_look` 照 `ai-publish-blocked` 的一行；`p_hint_*` 照 `ai-publish-desktop` 的提醒，几条就几行。

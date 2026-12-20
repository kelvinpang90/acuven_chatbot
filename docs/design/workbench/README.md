# 工作台的视觉稿

- 登录页与改密码页：Kelvin 2026-12-18 确认深浅两套主题、英文文案、AI Chatbot 的新标记；同日定：第一次打开固定用白色。
- 对话列表与详情（`inbox-*`、`chat-*`、`template-*`）：Kelvin 2026-12-20 确认。规则见「对话列表与详情」一节。
- 工作台分配（`assign-*`、`transfer-*`、`alerts-*`）：Kelvin 2026-12-20 确认。规则见最后一节「工作台分配」。

本目录只管外观与文案。流程、接口与安全规则以 [DESIGN_WORKBENCH.md](../../product/DESIGN_WORKBENCH.md) 和登记的任务为准。

| 文件 | 内容 |
| --- | --- |
| `boards/*.html` | 85 张画板，断网也能用浏览器打开；点右上角的太阳或月亮切换主题，地址后加 `#dark` 直接看黑色 |
| `colors.css` | 两套主题的颜色，变量名 `--wb-*`；前端照抄变量名与取值。公司标记的四个渐变色不随主题变，留在标记的 SVG 里 |
| `inbox.css` | 对话列表与详情的画板共用的样式，只用 `colors.css` 的变量，没有新颜色 |
| `assign.css` | 工作台分配的画板另加的样式，接在 `inbox.css` 后面，没有新颜色 |
| [COPY.md](COPY.md) | 登录、改密码与页头的文案，英文与中文 |
| [COPY-INBOX.md](COPY-INBOX.md) | 对话列表、详情、回复与发模板的文案，英文与中文 |
| [COPY-ASSIGN.md](COPY-ASSIGN.md) | 上线状态、排队、接手、转出与指定、分配记录、提醒的文案，英文与中文 |
| `reference/*.png` | 登录页的四张截图（桌面、手机 × 白、黑） |

## 画板

| 画板 | 画的是什么 |
| --- | --- |
| `login-desktop`、`login-phone` | 登录 |
| `login-desktop-zh`、`login-phone-zh` | 登录，切换成中文 |
| `login-wrong-phone` | 登录：信息不对 |
| `first-password-desktop`、`first-password-phone` | 临时密码登录后，必须先设置新密码 |
| `password-desktop`、`password-phone` | 自己改密码 |
| `home-desktop`、`home-phone` | 登录之后，对话列表做好之前的样子；做好后由 `inbox-*` 取代；`state-password-changed`、`state-sign-out-failed` 从那以后也只看提示的字与颜色，不看外框 |
| `state-loading`、`state-off`、`state-offline` | 正在读取、这里没有开工作台、连不上 |
| `state-signing-in`、`state-locked`、`state-crowded`、`state-signed-out` | 登录：等待中、试错太多次、登录的人太多、登录已失效 |
| `state-password-rules`、`state-password-wrong`、`state-password-unsure` | 改密码：不合规则、当前密码不对、不确定有没有改成 |
| `state-password-changed`、`state-sign-out-failed` | 登录之后：密码已改、没能确认退出 |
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
  `home-*` 那条「放不下时两个按钮换到下一行」只在 1000 像素起还用得着；账号按钮上的用户名放不下用省略号截短，完整的放在 `title` 里。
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

# 工作台的视觉稿

- 登录页与改密码页：Kelvin 2026-12-18 确认深浅两套主题、英文文案、AI Chatbot 的新标记；同日定：第一次打开固定用白色。
- 对话列表与详情（`inbox-*`、`chat-*`、`template-*`）：Kelvin 2026-12-20 确认。规则见最后一节。

本目录只管外观与文案。流程、接口与安全规则以 [DESIGN_WORKBENCH.md](../../product/DESIGN_WORKBENCH.md) 和登记的任务为准。

| 文件 | 内容 |
| --- | --- |
| `boards/*.html` | 54 张画板，断网也能用浏览器打开；点右上角的太阳或月亮切换主题，地址后加 `#dark` 直接看黑色 |
| `colors.css` | 两套主题的颜色，变量名 `--wb-*`；前端照抄变量名与取值。公司标记的四个渐变色不随主题变，留在标记的 SVG 里 |
| `inbox.css` | 对话列表与详情的画板共用的样式，只用 `colors.css` 的变量，没有新颜色 |
| [COPY.md](COPY.md) | 登录、改密码与页头的文案，英文与中文 |
| [COPY-INBOX.md](COPY-INBOX.md) | 对话列表、详情、回复与发模板的文案，英文与中文 |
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
- **回复框**：没有单独的「接手」按钮，直接回复就接手，框上先说清楚。不开分配的渠道回复后没有名下同事，`take_ai`、`take_wait` 说「归你」不准，有意接受。名下是别人而我不是主管时，没有回复框，只有一句 `others`。窗口关了，框还在但禁用，主按钮换成发模板。
- **没送成的**：虚线框，排在消息里按时刻该在的位置，时刻写在说明前面（`2:21 pm · Not sent.`；画板上没有画时刻，设计 D-31 要求带上）。
- **交还**：按下就交还，不再问一遍；结果写在回复框上面。
- **弹出的**（账号菜单、选模板）：桌面居中，手机贴着底边；Esc、关闭键都能关，焦点不跑到后面去。
- **骨架**（正在读取的灰条）慢慢闪，系统设了减少动态效果时不闪。
- **画板没画、只在文案表里的**：`t_team`、`more`、`older`、`tpl_need`、`until_today`、`too_long`、`no_answer`。`more` 与 `older` 用次要按钮，居中；`tpl_need` 写在那一项下面，用 `--wb-error`；
  `too_long` 照 `chat-handback-failed` 的红提示；`no_answer` 照 `chat-unsent` 里不确定的那一条，后面的按钮是 `resend`。

# 工作台登录页与改密码页的视觉稿

Kelvin 2026-12-18 确认：深浅两套主题、英文文案、AI Chatbot 的新标记；同日定：第一次打开固定用白色。

本目录只管外观与文案。流程、接口与安全规则以 [DESIGN_WORKBENCH.md](../../product/DESIGN_WORKBENCH.md) 和登记的任务为准。

| 文件 | 内容 |
| --- | --- |
| `boards/*.html` | 24 张画板，断网也能用浏览器打开；点右上角的太阳或月亮切换主题，地址后加 `#dark` 直接看黑色 |
| `colors.css` | 两套主题的颜色，变量名 `--wb-*`；前端照抄变量名与取值。公司标记的四个渐变色不随主题变，留在标记的 SVG 里 |
| [COPY.md](COPY.md) | 全部文案，英文与中文 |
| `reference/*.png` | 登录页的四张截图（桌面、手机 × 白、黑） |

## 画板

| 画板 | 画的是什么 |
| --- | --- |
| `login-desktop`、`login-phone` | 登录 |
| `login-desktop-zh`、`login-phone-zh` | 登录，切换成中文 |
| `login-wrong-phone` | 登录：信息不对 |
| `first-password-desktop`、`first-password-phone` | 临时密码登录后，必须先设置新密码 |
| `password-desktop`、`password-phone` | 自己改密码 |
| `home-desktop`、`home-phone` | 登录之后 |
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

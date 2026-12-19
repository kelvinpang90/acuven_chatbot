# 工作台对话列表与详情的文案

英文是主稿，也是默认语言；中文是切换后的版本，按意思写，不逐句对译。页头、重试、取消这些已有的字照 [COPY.md](COPY.md)。大括号里的是会换的内容。

| 键 | 出现在哪里 | English | 中文 |
| --- | --- | --- | --- |
| `all` | 筛选：全部 | All | 全部 |
| `waiting` | 标签：要人工、还没人接；筛选：要人工的全部，含已分给同事而还没回的 | Waiting | 等人工 |
| `team` | 筛选：同事在处理的 | With team | 人工处理中 |
| `mine` | 筛选：我名下的 | Mine | 我的 |
| `numbers` | 筛选：号码（只有一个号码时不显示） | All WhatsApp numbers | 全部 WhatsApp 号码 |
| `t_ai` | 标签：AI 在回答 | With AI | AI 在处理 |
| `t_you` | 标签：在我名下 | With you | 我在处理 |
| `t_who` | 标签：在某位同事名下 | With {name} | {name} 在处理 |
| `t_team` | 标签：人工处理中，没有记名 | With your team | 同事在处理 |
| `t_phone` | 标签：有人在手机 App 上回过 | Answered by phone | 手机上回过 |
| `more` | 列表：读更多 | Show more | 再看一些 |
| `empty_h` | 列表空：标题 | Nothing here right now | 现在没有对话 |
| `empty_sub` | 列表空：说明 | New WhatsApp chats show up on their own. No need to refresh. | 有新的 WhatsApp 对话会自动出现，不用刷新。 |
| `empty_f` | 筛选后空：标题 | No one’s waiting | 没有人在等 |
| `empty_f_sub` | 筛选后空：说明 | When a customer asks for a person, their chat shows up here. | 顾客要找真人时，对话会出现在这里。 |
| `list_bad` | 列表读不出：标题 | We couldn’t load your chats | 对话没有读出来 |
| `chat_bad` | 对话读不出：标题 | We couldn’t open this chat | 这段对话没有打开 |
| `bad_sub` | 读不出：说明 | Try again in a moment. | 请稍后再试。 |
| `none_h` | 没有打开对话：标题 | Pick a chat to read it | 选一段对话 |
| `none_sub` | 没有打开对话：说明 | AI is handling the rest until you step in. | 没有人接手的，AI 会继续回答。 |
| `gone_h` | 对话看不到了：标题 | You no longer have access to this chat | 你看不到这段对话了 |
| `gone_sub` | 对话看不到了：说明 | It may have been given to someone else. | 它可能已经归别人负责。 |
| `back` | 手机：返回（读屏） | Back to chats | 返回列表 |
| `account` | 手机：账号按钮（读屏） | Your account | 你的账号 |
| `close` | 关闭（读屏与按钮） | Close | 关闭 |
| `s_ai` | 对话页头：AI 在回答 | AI is handling this | 由 AI 处理 |
| `s_wait` | 对话页头：在等人工 | Asked for a person at {time} | {time} 要找真人 |
| `s_you` | 对话页头：在我名下 | You’re handling this | 由你处理 |
| `s_who` | 对话页头：在同事名下 | {name} is handling this | 由 {name} 处理 |
| `handback` | 按钮：交还给 AI | Hand back to AI | 交还给 AI |
| `handing` | 按钮：交还中 | Handing back… | 正在交还… |
| `older` | 消息：往前翻 | Show earlier messages | 看更早的消息 |
| `today` | 消息：日期 | Today | 今天 |
| `by_ai` | 消息：AI 发的 | AI | AI |
| `by_phone` | 消息：在手机 App 上发的 | Sent from phone | 手机上发的 |
| `by_you` | 消息：我发的 | You | 我 |
| `write` | 回复框：占位字 | Write a reply… | 写回复… |
| `send` | 按钮：发送 | Send | 发送 |
| `sending` | 消息：正在发 | Sending… | 正在发送… |
| `use_tpl` | 按钮：发模板 | Use a template | 发模板 |
| `until` | 回复框下：什么时候关 | You can reply until {time} tomorrow. | 明天{time} 前都能回复。 |
| `until_today` | 回复框下：窗口今天就关 | You can reply until {time} today. | 今天{time} 前都能回复。 |
| `too_long` | 回复框上：写得太长 | That’s too long for one message. Keep it to 4,096 characters. | 一条消息放不下，请控制在 4096 个字符以内。 |
| `take_ai` | 回复框上：AI 在回答 | AI has this one. If you reply, it stops and the chat is yours. | AI 正在回答。你一回复，AI 就停下，对话归你。 |
| `take_wait` | 回复框上：在等人工 | This customer is waiting for a person. Reply to take the chat. | 顾客在等真人。你回复后，对话归你。 |
| `others` | 回复框处：在同事名下 | {name} is handling this chat. Only {name} or a supervisor can reply. | 这段对话由 {name} 处理，只有 {name} 或主管能回复。 |
| `shut` | 回复框：窗口已关，占位字 | Replies are closed | 现在不能直接回复 |
| `shut_sub` | 回复框上：窗口已关 | WhatsApp only allows free-form replies within 24 hours of the customer’s last message. Send a template to pick the chat back up. | 顾客最后一次来信已超过 24 小时，WhatsApp 不允许直接回复。要联系顾客，请发模板。 |
| `failed` | 消息：没发出 | Not sent. | 没有发出。 |
| `resend` | 消息：重发 | Send again | 重发 |
| `maybe` | 消息：不确定发没发出 | We can’t tell if this one went through. Check with the customer before you resend. | 不确定有没有发出。再发之前请先确认顾客收到没有。 |
| `no_answer` | 消息：没等到应答，重发不会发两遍 | We lost the connection. Send again and it’ll only go out once. | 连接断了，不确定有没有发出。点重发，不会发两遍。 |
| `reuse` | 消息：把这段字放回回复框 | Copy to reply box | 放回回复框 |
| `taken` | 回复被拒：被别人先接了 | {name} got here first, so your reply wasn’t sent. Your text is still below. | {name} 已经先接了这段对话，你的回复没有发出。写好的字还在下面。 |
| `copy` | 回复被拒：复制写好的字 | Copy text | 复制文字 |
| `given` | 交还后 | AI is back on this chat. Reply any time to take it again. | 已交还，由 AI 继续回答。想再接手，直接回复就行。 |
| `not_given` | 交还没成功 | We couldn’t hand this back. Try again in a moment. | 没有交还成功，请稍后再试。 |
| `lost` | 页面顶：连接断了 | Connection lost. New messages may be missing while we reconnect. | 连接断了，正在重连。这段时间的新消息可能没有显示。 |
| `tpl_h` | 选模板：标题 | Send a template | 发模板 |
| `tpl_val` | 选模板：第几个空 | Blank {n} | 第 {n} 个空 |
| `tpl_pre` | 选模板：预览 | What the customer will see | 顾客会看到 |
| `tpl_send` | 选模板：按钮 | Send template | 发送模板 |
| `tpl_need` | 选模板：有空没填 | Fill this in before sending. | 这一项要填。 |
| `tpl_none` | 选模板：一个都没有，标题 | No templates yet | 还没有模板 |
| `tpl_none_sub` | 选模板：一个都没有，说明 | This number has no approved templates. Ask whoever set up your account to add one. | 这个号码还没有审批过的模板，请联系给你开通账号的人。 |

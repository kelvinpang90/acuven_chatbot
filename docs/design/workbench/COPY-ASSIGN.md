# 工作台分配的文案

英文是主稿，也是默认语言；中文是切换后的版本，按意思写，不逐句对译。已有的字照 [COPY.md](COPY.md) 与 [COPY-INBOX.md](COPY-INBOX.md)。大括号里的是会换的内容；中文里填进去的是「你」时，两边不留空格。

| 键 | 出现在哪里 | English | 中文 |
| --- | --- | --- | --- |
| `on` | 上线状态：在线 | You’re online | 你在线 |
| `on_sub` | 上线状态：在线，说明 | New chats can come to you. | 新对话会分给你。 |
| `off` | 上线状态：离开 | You’re away | 你已离开 |
| `off_sub` | 上线状态：离开，说明 | New chats won’t come to you. | 新对话不会分给你。 |
| `auto_off` | 上线状态：不是自己点的离开，说明 | We set you to away. Go online when you’re ready for more chats. | 系统把你设成了离开，准备好了再上线。 |
| `go_on` | 按钮：上线 | Go online | 上线 |
| `go_off` | 按钮：离开 | Set as away | 设为离开 |
| `not_set` | 上线状态没改成 | We couldn’t change your status. Try again in a moment. | 状态没有改成，请稍后再试。 |
| `queue` | 筛选：还没人接、在排队的 | Queue | 排队中 |
| `queues` | 筛选：哪个组的队列；选了「排队中」才出现 | All queues | 全部组 |
| `t_queue` | 标签：在排队 | In queue | 排队中 |
| `since` | 列表：哪个组、排了多久 | {group} · since {time} | {group} · {time} 起 |
| `empty_q` | 排队的一段都没有：标题 | The queue is clear | 现在没有人排队 |
| `empty_q_sub` | 排队的一段都没有：说明 | Chats wait here when no one’s free to take them. | 没有同事能接的时候，对话会排在这里。 |
| `due` | 列表：分到了我，还没回 | Reply by {time} | {time} 前回复 |
| `s_due` | 对话页头：分到了我，还没回 | Reply by {time} to keep this chat | {time} 前没回复，对话会被收回 |
| `s_queue` | 对话页头：在排队 | In the {group} queue since {time} | {time} 起在「{group}」排队 |
| `take` | 按钮：接手，不先回复 | Take this chat | 接手 |
| `take_queue` | 回复框上：在排队 | No one has this chat yet, and AI is still replying. Take it, or just reply. | 还没有同事接，AI 仍在回答。可以先接手，也可以直接回复。 |
| `claim_lost` | 接手被拒：被别人先接了 | {name} took this chat first. | {name} 已经先接了这段对话。 |
| `not_taken` | 没接成 | We couldn’t give you this chat. Try again in a moment. | 没有接成，请稍后再试。 |
| `assign` | 按钮：主管指定 | Assign | 指定 |
| `assign_h` | 主管指定：标题 | Assign this chat | 指定给谁 |
| `assigning` | 按钮：指定中 | Assigning… | 正在指定… |
| `transfer` | 按钮：同事转出 | Transfer | 转出 |
| `transfer_h` | 同事转出：标题 | Transfer this chat | 转给谁 |
| `moving` | 按钮：转出中 | Transferring… | 正在转… |
| `acts` | 手机：更多操作（读屏） | More actions | 更多操作 |
| `people` | 转给谁：同事 | People | 同事 |
| `groups` | 转给谁：组 | Queues | 组 |
| `online` | 同事的状态：在线 | Online | 在线 |
| `away` | 同事的状态：离开 | Away | 离开 |
| `hand_0` | 同事手上的对话：没有 | No chats | 手上没有对话 |
| `hand_1` | 同事手上的对话：一段 | 1 chat | 手上 1 段 |
| `hand_n` | 同事手上的对话：几段 | {n} chats | 手上 {n} 段 |
| `me` | 名单里的自己 | {name} (you) | {name}（你） |
| `g_on` | 组里有几个人在线 | {n} online | {n} 人在线 |
| `g_off` | 组里没有人在线 | No one online | 没有人在线 |
| `away_warn` | 转给离开的同事 | {name} is away and may not see this right away. | {name} 不在线，可能不会马上看到。 |
| `to_queue` | 转给组：之后会怎样 | The next person free in {group} gets this chat. AI replies until then. | 「{group}」里有空的同事会接到，在那之前由 AI 回答。 |
| `to_queue_phone` | 转给组：有人在手机上回过的对话 | Someone replied from the phone, so this won’t be assigned on its own. A colleague in {group} has to take it. | 有人在手机上回过，这段对话不会自动分配，要「{group}」的同事自己来接。 |
| `no_people` | 没有别的同事可选：标题 | There’s no one else to pick | 没有别的同事可选 |
| `no_people_sub` | 没有别的同事可选：说明 | Send it to a queue instead. | 可以转给一个组。 |
| `team_bad` | 名单读不出：标题 | We couldn’t load your team | 同事名单没有读出来 |
| `moved` | 转出或指定之后：归谁 | {name} has this chat now. | 这段对话现在归 {name}。 |
| `moved_q` | 转给组之后：还没人接 | This chat is in the {group} queue now. | 已转到「{group}」，正在排队。 |
| `move_lost` | 转不了：已经归别人 | {name} already has this chat, so nothing changed. | 这段对话已经归 {name}，没有改动。 |
| `target_gone` | 转不了：对方的账号停用或到期 | {name} can’t take chats any more. Pick someone else. | {name} 的账号已经停用，请换一位。 |
| `not_moved` | 没转成 | We couldn’t move this chat. Try again in a moment. | 没有转成，请稍后再试。 |
| `timed_out` | 正在写的时候到时被收回 | Time ran out, so this chat went back to the queue. Your text is still below. | 没有在时限内回复，对话已被收回。写好的字还在下面。 |
| `timed_out_ai` | 正在写的时候到时，对话回到 AI | Time ran out, so AI has this chat again. Your text is still below. | 没有在时限内回复，对话已回到 AI。写好的字还在下面。 |
| `moved_off` | 正在写的时候归了别人 | {name} has this chat now. Your text is still below. | 这段对话现在归 {name}。写好的字还在下面。 |
| `alerts` | 提醒：标题与按钮（读屏） | Alerts | 提醒 |
| `alerts_n` | 提醒按钮：有未读（读屏） | Alerts, {n} unread | 提醒，{n} 条未读 |
| `unread` | 提醒：未读（读屏） | Unread | 未读 |
| `read_all` | 提醒：全部标成已读 | Mark all as read | 全部已读 |
| `n_queue` | 提醒：某组开始有人排队 | A chat is waiting in the {group} queue | 「{group}」有对话在排队 |
| `n_timeout` | 提醒：同事没及时回 | {name} didn’t reply in time, so the chat was taken back | {name} 没有及时回复，对话已收回 |
| `n_you` | 提醒：我没及时回 | You didn’t reply in time, so the chat was taken back and you were set to away | 你没有及时回复，对话已收回，你的状态改成了离开 |
| `n_account` | 提醒：账号有改动 | {name}’s account was updated | {name} 的账号有改动 |
| `no_alerts` | 没有提醒：标题 | You’re all caught up | 没有提醒 |
| `no_alerts_sub` | 没有提醒：说明 | We’ll tell you here when something needs you. | 有事要你处理时，会在这里提醒。 |
| `alerts_bad` | 提醒读不出：标题 | We couldn’t load your alerts | 提醒没有读出来 |
| `you_s` | 记录里的我，在句首 | You | 你 |
| `you_o` | 记录里的我，在句中 | you | 你 |
| `admin` | 记录里的管理号码 | An admin number | 管理号码 |
| `e_ask` | 记录：顾客要人工 | Customer asked for a person | 顾客要找真人 |
| `e_menu` | 记录：发了类别选单 | AI asked what it’s about | AI 问了是哪一类问题 |
| `e_group` | 记录：定了组 | Sorted into {group} | 归到「{group}」 |
| `e_queue` | 记录：进了队列 | No one was free, so it joined the {group} queue | 没有同事有空，进入「{group}」排队 |
| `e_auto` | 记录：自动分配 | Assigned to {name} | 分给了 {name} |
| `e_assign` | 记录：主管指定 | {who} assigned this to {name} | {who} 指定给 {name} |
| `e_take` | 记录：接手 | {who} took this chat | {who} 接手了 |
| `e_move` | 记录：转给同事 | {who} transferred this to {name} | {who} 转给了 {name} |
| `e_move_q` | 记录：转给组 | {who} moved this to the {group} queue | {who} 转到了「{group}」 |
| `e_late` | 记录：到时收回 | {who} didn’t reply in time | {who} 没有及时回复 |
| `e_off` | 记录：不再归谁 | No longer assigned to {name} | 不再归 {name} |
| `e_back` | 记录：交还 | {who} handed this back to AI | {who} 交还给了 AI |
| `e_end` | 记录：其它原因回到 AI | Back with AI | 回到 AI |

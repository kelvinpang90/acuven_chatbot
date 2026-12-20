# 工作台设置页的文案

英文是主稿，也是默认语言；中文是切换后的版本，按意思写，不逐句对译。已有的字照 [COPY.md](COPY.md)、[COPY-INBOX.md](COPY-INBOX.md) 与 [COPY-ASSIGN.md](COPY-ASSIGN.md)。大括号里的是会换的内容；中文里填进去的是「你」时，两边不留空格。

| 键 | 出现在哪里 | English | 中文 |
| --- | --- | --- | --- |
| `set` | 页头与手机菜单：设置；这一页的标题 | Settings | 设置 |
| `p_rules` | 设置里的第一块 | Assignment | 分配 |
| `p_groups` | 设置里的第二块 | Groups | 组 |
| `p_topics` | 设置里的第三块 | Topics | 类别 |
| `set_bad` | 设置读不出：标题 | We couldn’t load these settings | 设置没有读出来 |
| `keep` | 按钮：保存 | Save | 保存 |
| `saving` | 按钮：保存中 | Saving… | 正在保存… |
| `unsaved` | 底边：有改动还没保存 | You have unsaved changes. | 有改动还没保存。 |
| `discard` | 按钮：不要这些改动 | Discard | 放弃改动 |
| `saved` | 底边：保存好了 | Saved. New chats follow these settings from now on. | 已保存，之后的新对话按这个来。 |
| `not_kept` | 没保存成 | We couldn’t save that. Try again in a moment. | 没有保存成功，请稍后再试。 |
| `fix` | 底边：有一项填得不对 | Check the fields marked in red. | 标红的地方需要改一下。 |
| `not_lead` | 改不了：我已经不是主管，标题 | You’re no longer a supervisor | 你已经不是主管 |
| `not_lead_sub` | 改不了：我已经不是主管，说明 | Only supervisors can change settings, so this wasn’t saved. | 只有主管能改设置，这次改动没有保存。 |
| `gone` | 改不了：刚被别人删掉 | Someone just deleted this. We’ve refreshed the list. | 这一项刚被删掉，列表已更新。 |
| `leave_h` | 没保存就离开：标题 | Leave without saving? | 不保存就离开？ |
| `leave_sub` | 没保存就离开：说明 | Your changes will be lost. | 刚才的改动会丢掉。 |
| `stay` | 没保存就离开：留下 | Keep editing | 继续修改 |
| `leave` | 没保存就离开：离开 | Leave | 离开 |
| `r_sub` | 分配：说明 | When a customer asks for a person, this is how we choose who gets the chat. | 顾客要找真人时，按这里的设置决定分给谁。 |
| `r_way` | 分配：基础分法 | Who’s next | 下一段分给谁 |
| `r_way_sub` | 分配：基础分法，说明 | Customers who come back go to the person who helped them last, if they’re free. | 顾客再来时，上次接待的同事有空就优先分给他。 |
| `r_turns` | 基础分法：轮流 | Take turns | 轮流 |
| `r_turns_sub` | 基础分法：轮流，说明 | Goes to whoever has gone longest without a new chat. | 分给最久没有分到对话的同事。 |
| `r_few` | 基础分法：手上最少 | Fewest chats first | 手上最少的先 |
| `r_few_sub` | 基础分法：手上最少，说明 | Goes to whoever has the fewest chats right now. | 分给手上对话最少的同事。 |
| `r_max` | 分配：一个人最多几段 | Chats per person | 每人最多几段 |
| `r_max_sub` | 分配：一个人最多几段，说明 | We stop assigning at this number. People can still take more themselves. | 到了这个数就不再自动分。同事自己接手不受限制。 |
| `r_reply` | 分配：多久内要回复 | Time to reply | 多久内要回复 |
| `r_reply_sub` | 分配：多久内要回复，说明 | If there’s no reply by then, we take the chat back and set that person to away. | 到时还没回复，对话会被收回，这位同事变为离开。 |
| `r_idle` | 分配：多久没动就算离开 | Set to away after | 多久没动算离开 |
| `r_idle_sub` | 分配：多久没动就算离开，说明 | If someone does nothing in the inbox for this long, new chats stop coming to them. | 同事在页面上这么久没有操作，就不再分新对话给他。 |
| `r_group` | 分配：默认组 | Default group | 默认组 |
| `r_group_sub` | 分配：默认组，说明 | Gets every chat that doesn’t fit a topic. | 归不到任何类别的对话都进这个组。 |
| `r_pick` | 组的下拉：还没有选 | Choose a group | 选一个组 |
| `r_need` | 默认组：没有选，提醒 | You haven’t chosen one yet. | 还没有选。 |
| `r_gone` | 选的组刚被删掉 | That group was just deleted. Choose another. | 这个组刚被删掉，请换一个。 |
| `r_menu` | 分配：等顾客选类别 | Wait for a topic | 等顾客选类别 |
| `r_menu_sub` | 分配：等顾客选类别，说明 | When AI can’t tell what a chat is about, it asks the customer to pick a topic. If they don’t answer in time, the chat goes to the default group. | AI 判断不了是哪一类时，会请顾客选一个。到时没有选，就进默认组。 |
| `u_chats` | 单位：段 | chats | 段 |
| `u_min` | 单位：分钟 | minutes | 分钟 |
| `u_sec` | 单位：秒 | seconds | 秒 |
| `range` | 数填得不对 | Enter a whole number from {a} to {b}. | 请填 {a} 到 {b} 之间的整数。 |
| `g_sub` | 组：说明 | Chats go to a group first, then to someone in it. One person can be in several groups. | 对话先进组，再分给组里的同事。一个人可以在几个组里。 |
| `g_new` | 组：按钮与弹窗标题，新建 | New group | 新建组 |
| `g_default` | 组：默认组的小标 | Default | 默认 |
| `g_none` | 组：里面没有人 | No one’s in this group, so its chats just wait in the queue. | 组里还没有人，进来的对话只能排队。 |
| `g_empty_h` | 组：一个都没有，标题 | No groups yet | 还没有组 |
| `g_empty_sub` | 组：一个都没有，说明 | Create one, then add people to it. | 先新建一个组，再把同事加进去。 |
| `g_members` | 组：按钮，成员 | People | 成员 |
| `g_rename` | 组：按钮，改名 | Rename | 改名 |
| `del` | 按钮：删除 | Delete | 删除 |
| `g_name` | 组：名称 | Group name | 组的名称 |
| `g_create` | 新建组：按钮 | Create group | 新建 |
| `g_rename_h` | 改名：标题 | Rename {group} | 给「{group}」改名 |
| `g_taken` | 组：名称已有 | You already have a group with this name. | 已经有同名的组了。 |
| `g_bad` | 组：名称不能用 | Use 1 to 64 characters, without long gaps. | 请用 1 到 64 个字符，中间不要留一长串空格。 |
| `g_mem_h` | 成员：标题 | Who’s in {group}? | 「{group}」里有谁 |
| `g_mem_sub` | 成员：说明 | Anyone you take out keeps the chats they already have. | 移出去的同事，手上的对话不变。 |
| `g_mem_ask` | 成员：名单里没有要找的人 | Can’t find someone? Ask whoever set up your account to add them. | 名单里没有的人，请联系给你开通账号的人添加。 |
| `g_off_acc` | 成员：账号已停用 | Account off | 账号已停用 |
| `g_mem_gone` | 成员：有人的账号刚停用 | One of these accounts was just turned off. Check the list and save again. | 有一位同事的账号刚停用，请看一下名单再保存。 |
| `g_del_h` | 删组：标题 | Delete {group}? | 删除「{group}」？ |
| `g_del_sub` | 删组：说明 | Chats waiting in its queue move to {default}. Chats people already have stay with them. | 在排队的对话会移到「{default}」，同事手上的对话不变。 |
| `g_del_sub_no` | 删组：说明，没有默认组时 | You can’t undo this. | 删掉后不能恢复。 |
| `g_del` | 删组：按钮 | Delete group | 删除 |
| `g_stuck_h` | 删不了：标题 | You can’t delete {group} yet | 「{group}」现在还不能删 |
| `g_stuck_default` | 删不了：它是默认组 | It’s your default group. Choose another default group first. | 它是默认组，请先把默认组换成别的。 |
| `g_stuck_topics` | 删不了：还有类别归它 | These topics still go to it: {topics}. Give them another group first. | 还有类别归它：{topics}。请先给它们换一个组。 |
| `g_stuck_none` | 删不了：没有默认组可以接 | This group still has chats, and there’s no default group to take them over. Choose a default group first. | 这个组还有对话，又没有默认组可以接。请先选一个默认组。 |
| `g_to_rules` | 删不了：去改默认组 | Go to Assignment | 去「分配」 |
| `g_to_topics` | 删不了：去改类别 | Go to Topics | 去「类别」 |
| `t_sub` | 类别：说明 | AI sorts each chat into a topic, and the topic decides which group gets it. When AI can’t tell, the customer picks from this list in WhatsApp, in this order. | AI 先判断对话是哪一类，再进对应的组。判断不了时，顾客会在 WhatsApp 里看到这份选单，次序就是这里的次序。 |
| `t_new` | 类别：按钮与弹窗标题，新建 | New topic | 新建类别 |
| `t_none_h` | 类别：一个都没有，标题 | No topics yet | 还没有类别 |
| `t_none_sub` | 类别：一个都没有，说明 | For now, every chat goes to {default}. | 现在所有对话都进「{default}」。 |
| `t_none_sub_no` | 类别：一个都没有，也没有默认组 | Add one to start sorting chats into groups. | 加一个类别，对话就能分到不同的组。 |
| `t_full` | 类别：满 10 个 | You have 10 topics, the most a WhatsApp menu can show. Delete one to add another. | 已有 10 个类别，WhatsApp 选单最多放 10 个。要加新的，请先删掉一个。 |
| `t_need_group` | 类别：一个组都没有 | Create a group first, then add topics that go to it. | 请先新建一个组，再加归到它的类别。 |
| `t_to` | 类别：进哪个组 | Goes to {group} | 进「{group}」 |
| `t_up` | 类别：往前移（读屏） | Move {topic} up | 「{topic}」往前移 |
| `t_down` | 类别：往后移（读屏） | Move {topic} down | 「{topic}」往后移 |
| `edit` | 按钮：修改 | Edit | 修改 |
| `t_edit_h` | 改类别：标题 | Edit topic | 修改类别 |
| `t_name` | 类别：名称 | Name | 名称 |
| `t_name_sub` | 类别：名称，说明 | Customers see this in the menu. | 顾客在选单里看到的就是它。 |
| `t_desc` | 类别：说明 | What it covers (optional) | 包括哪些问题（可不填） |
| `t_desc_sub` | 类别：说明下面的字 | Only AI reads this. The clearer it is, the better AI sorts. | 只给 AI 看，写得越清楚，分得越准。 |
| `t_group` | 类别：组 | Which group gets it | 进哪个组 |
| `t_create` | 新建类别：按钮 | Create topic | 新建 |
| `t_taken` | 类别：名称已有 | You already have a topic with this name. | 已经有同名的类别了。 |
| `t_number` | 类别：名称是一个数 | Use words, not just a number. Customers can reply with a number to pick from the menu. | 名称不能只是一个数字，因为顾客可以回复数字来选。 |
| `t_long` | 类别：名称为空或太长 | Use 1 to 24 characters. | 请用 1 到 24 个字符。 |
| `t_desc_long` | 类别：说明太长 | Keep it to 255 characters. | 请控制在 255 个字符以内。 |
| `t_del_h` | 删类别：标题 | Delete {topic}? | 删除「{topic}」？ |
| `t_del_sub` | 删类别：说明 | It comes off the menu for customers. Chats already in a group stay where they are. | 顾客的选单里不再有它。已经进了组的对话不变。 |
| `t_del` | 删类别：按钮 | Delete topic | 删除 |
| `t_not_moved` | 类别：次序没改成 | We couldn’t save the new order. This is the order customers see now. | 次序没有保存成功，下面是顾客现在看到的次序。 |

# 「AI 资料」的文案

英文是主稿，也是默认语言；中文是切换后的版本，按意思写，不逐句对译。大括号里的是会换的内容。没保存就离开照 [COPY-SETTINGS.md](COPY-SETTINGS.md) 的 `leave_h` 那几句。

| 键 | 出现在哪里 | English | 中文 |
| --- | --- | --- | --- |
| `ai` | 页头、手机菜单与这一页的标题 | AI info | AI 资料 |
| `back` | 返回键的读屏名字 | Back | 返回 |
| `close` | 关闭键的读屏名字 | Close | 关闭 |
| `n_company` | 第一块 | Company | 公司 |
| `n_hours` | 第二块 | Opening hours | 营业时间 |
| `n_products` | 第三块 | Products and services | 商品与服务 |
| `n_faq` | 第四块 | Questions | 常见问题 |
| `n_policy` | 第五块 | Policies | 规定 |
| `n_voice` | 第六块 | How AI talks | 说话方式 |
| `n_upload` | 上传 | Upload files | 上传文件 |
| `n_clash` | 矛盾 | Conflicts | 矛盾 |
| `n_versions` | 版本 | Versions | 版本 |
| `s_never` | 上面一条：从来没发布过 | Nothing’s live yet | 还没有发布过 |
| `s_never_sub` | 上面一条：从来没发布过，说明 | Customers won’t see any of this until you publish. | 发布之后，AI 才会用这些资料回答顾客。 |
| `s_handed` | 上面一条：由 Acuven 设好、刚交给客户，草稿还是空的 | Customers still get what Acuven set up | 顾客现在用的还是 Acuven 设好的资料 |
| `s_handed_sub` | 上面一条：同上，说明 | It stays that way until you publish your own. | 你发布自己的资料之后才会换掉。 |
| `s_diff` | 上面一条：草稿与现在用的不同 | You have changes that aren’t live | 有改动还没发布 |
| `s_same` | 上面一条：草稿与现在用的一样 | Everything’s live | 资料都已发布 |
| `s_live` | 上面一条：现在用的是哪一版 | Customers get version {v} · {time}, {name} | 顾客现在用的是第 {v} 版 · {time}，{name} |
| `used` | 用了多少 | {n} of 120 KB | {n} / 120 KB |
| `c_ok` | 矛盾检查：没有 | No conflicts | 没有发现矛盾 |
| `c_busy` | 矛盾检查：正在查 | Checking for conflicts… | 正在检查矛盾… |
| `c_clash` | 矛盾检查：有几处，点了去处理 | {n} conflicts to sort out | {n} 处矛盾要处理 |
| `c_cant` | 矛盾检查：查不了 | Not checked | 没有查过矛盾 |
| `c_over` | 矛盾检查：资料太多，不查 | Too long to check | 资料太多，没有检查 |
| `c_retry` | 按钮：再查一次 | Check again | 再查一次 |
| `try` | 按钮与标题：试聊 | Try it | 试聊 |
| `publish` | 按钮：发布 | Publish | 发布 |
| `save` | 按钮：保存 | Save | 保存 |
| `discard` | 按钮：不要这些改动 | Discard | 放弃改动 |
| `cancel` | 按钮：取消 | Cancel | 取消 |
| `done` | 按钮：弹窗里改好了 | Done | 改好了 |
| `add` | 按钮：加上 | Add | 添加 |
| `edit` | 按钮：改这一条 | Edit | 修改 |
| `del` | 按钮：删除 | Delete | 删除 |
| `ok` | 按钮：知道了 | OK | 知道了 |
| `again` | 按钮：重试 | Try again | 重试 |
| `unsaved` | 底边：有改动还没保存 | You have unsaved changes. | 有改动还没保存。 |
| `privacy` | 保存与上传的按钮旁 | What you upload or save goes to our AI provider to read and check for conflicts. Once published, AI may tell it to any customer, so leave out customer lists, costs and passwords. | 上传或保存的内容会自动交给 AI 供应商整理、检查矛盾；发布后，AI 可能说给任何顾客听。不要放顾客名单、成本价和密码。 |
| `saved_ai` | 底边：保存好了 | Saved to your draft. AI is checking everything again. Customers won’t see it until you publish. | 已存进草稿，AI 正在把全部资料重查一遍。发布之后顾客才会看到。 |
| `conflict409` | 底边：存的时候发现别人刚改过 | Someone else just changed this, so yours wasn’t saved. Copy what you typed, then load the latest. | 这一块刚被别人改过，你的改动没有保存。先复制你填的，再读取最新的。 |
| `copy_mine` | 按钮：复制我填的 | Copy mine | 复制我填的 |
| `reload` | 按钮：读取最新的 | Load latest | 读取最新的 |
| `stale` | 发布、处理矛盾、放进草稿时，草稿刚被别人改过 | Someone else just changed the draft. We’ve loaded the latest, so check it and try again. | 草稿刚被别人改过。已经读取最新的，请看过再试一次。 |
| `stale_live` | 退回时，别人刚发布或退回过 | Someone else just changed what customers get. Check the list and try again. | 顾客用的版本刚被别人换过。请看过名单再试一次。 |
| `draft_full` | 保存时：草稿超过 200 KB | Not saved. The draft can hold up to 200 KB, so cut something first. | 没有保存。草稿最多 200 KB，请先删掉一些。 |
| `full_rows` | 加一条时：这一块满了 | That’s the most you can have here ({n}). Delete one first. | 这里最多 {n} 条，请先删掉一条。 |
| `full_text` | 格子下面：字数太多 | Keep this to {n} characters. | 最多 {n} 字。 |
| `fix` | 底边：有一项填得不对 | Check the fields marked in red. | 标红的地方需要改一下。 |
| `i_company` | 公司：说明 | Who you are and how to reach you. | 你们是谁，怎么联系。 |
| `f_name` | 公司名 | Company name | 公司名 |
| `f_name_need` | 公司名没填 | Enter your company name. | 请填公司名。 |
| `f_about` | 一两句介绍 | What you do, in a sentence or two | 用一两句话介绍 |
| `f_addr` | 地址 | Addresses | 地址 |
| `f_addr_hint` | 地址：说明 | One per line, up to 10. | 一行一个，最多 10 个。 |
| `f_phone` | 对外电话 | Phone for customers | 对外电话 |
| `f_mail` | 对外邮箱 | Email for customers | 对外邮箱 |
| `f_web` | 网站 | Website | 网站 |
| `i_hours` | 营业时间：说明 | Write it the way you’d tell a customer. | 照平时告诉顾客的说法写就行。 |
| `f_hours` | 平日与休息日 | Usual hours | 平时 |
| `f_hours_hint` | 平日与休息日：说明 | Include the days you’re closed. | 休息的日子也写上。 |
| `f_holiday` | 公众假期 | Public holidays | 公众假期 |
| `i_products` | 商品与服务：说明 | AI quotes prices exactly as you write them. Up to 500. | 价钱照你填的说，不会换算。最多 500 项。 |
| `find` | 搜索框 | Search | 搜索 |
| `from_excel` | 按钮：用 Excel 导入 | Import from Excel | 用 Excel 导入 |
| `add_product` | 按钮：加一项 | Add | 添加 |
| `no_price` | 一项没有价钱 | No price | 没有价钱 |
| `shown` | 名单下面：看到几个 | Showing {a} of {b} | 已显示 {a} 项，共 {b} 项 |
| `pr_h` | 改商品：标题 | Edit item | 修改这一项 |
| `pr_new` | 加商品：标题 | Add item | 添加商品 |
| `pr_name` | 改商品：名称 | Name | 名称 |
| `pr_type` | 改商品：分类 | Category | 分类 |
| `pr_price` | 改商品：价钱 | Price | 价钱 |
| `pr_price_hint` | 改商品：价钱，说明 | Any wording works, like “from RM 59”. | 怎么写都行，例如「RM 59 起」。 |
| `pr_note` | 改商品：说明 | Details | 说明 |
| `i_faq` | 常见问题：说明 | What customers often ask, and what you want AI to say. Up to 200. | 顾客常问什么、你希望 AI 怎么答。最多 200 条。 |
| `add_faq` | 按钮：加一条问答 | Add question | 添加问题 |
| `fq_h` | 改问答：标题 | Edit question | 修改这条问答 |
| `fq_new` | 加问答：标题 | Add question | 添加问题 |
| `i_policy` | 规定：说明 | Delivery, payment, returns and anything else you go by. Up to 20. | 送货、付款、退换这些规定。最多 20 条。 |
| `add_policy` | 按钮：加一条规定 | Add policy | 添加规定 |
| `po_h` | 改规定：标题 | Edit policy | 修改这条规定 |
| `po_new` | 加规定：标题 | Add policy | 添加规定 |
| `po_title` | 改规定：标题那一格 | Title | 标题 |
| `po_text` | 改规定：内容那一格 | What the policy says | 内容 |
| `po_none` | 预先列出的规定，还没填 | Not filled in yet | 还没有填 |
| `po_1` | 预先列出的规定 | Delivery | 送货 |
| `po_2` | 预先列出的规定 | Payment | 付款 |
| `po_3` | 预先列出的规定 | Returns | 退换 |
| `po_4` | 预先列出的规定 | Warranty | 保修 |
| `i_voice` | 说话方式：说明 | AI answers in whatever language the customer writes in. | 顾客用什么语言写，AI 就用什么语言答。 |
| `v_name` | AI 的名字 | AI’s name | AI 的名字 |
| `v_name_hint` | AI 的名字：说明 | Customers are still told it’s an AI. | 顾客仍会知道对方是 AI。 |
| `v_tone` | 语气 | Tone | 语气 |
| `v_warm` | 语气：亲切 | Friendly | 亲切 |
| `v_warm_sub` | 语气：亲切，说明 | Warm and chatty | 像熟悉的店员 |
| `v_pro` | 语气：专业 | Professional | 专业 |
| `v_pro_sub` | 语气：专业，说明 | Polite and precise | 礼貌、准确 |
| `v_short` | 语气：简短 | Brief | 简短 |
| `v_short_sub` | 语气：简短，说明 | Straight to the point | 直接说重点 |
| `v_pass` | 一定要转给同事的话题 | Always pass to a person | 一定要转给同事的话题 |
| `v_pass_sub` | 一定要转给同事的话题：说明 | AI won’t try to answer these. | 碰到这些，AI 不自己回答。 |
| `v_pass_add` | 一定要转给同事的话题：输入框 | Add a topic | 添加话题 |
| `remove` | 去掉一个话题：读屏名字 | Remove {name} | 去掉「{name}」 |
| `i_upload` | 上传：说明 | Already have this written down? Upload it instead of typing. | 已经有现成的文件，上传就不用重新打字。 |
| `u_drop` | 上传：拖进来 | Drop a file here | 把文件拖到这里 |
| `u_drop_phone` | 上传：手机上没有拖放 | Upload a file | 上传一份文件 |
| `u_kinds` | 上传：收什么 | PDF (up to 20 pages), Word (.docx) or Excel (.xlsx), up to 10 MB. | PDF（最多 20 页）、Word（.docx）或 Excel（.xlsx），每份最多 10 MB。 |
| `u_pick` | 按钮：选文件 | Choose a file | 选择文件 |
| `u_list` | 上传：最近的 | Recent uploads | 最近上传 |
| `u_ready` | 上传：整理好了 | {n} items to check | 整理出 {n} 条，等你核对 |
| `u_check` | 按钮：去核对 | Check | 去核对 |
| `u_excel` | 上传：Excel 等着对列 | Tell us which column is which | 请选每一列是什么 |
| `u_match` | 按钮：去对列 | Match columns | 去选列 |
| `u_added` | 上传：已经放进草稿 | {n} items added on {time} | {time}放进了 {n} 条 |
| `u_reading` | 上传：AI 正在整理 | AI is reading this. It can take a minute or two, and you can leave this page. | AI 正在整理，可能要一两分钟。可以先离开这一页。 |
| `u_stop` | 按钮：不要了 | Cancel | 不要了 |
| `u_keep` | 上传：留多久 | We don’t keep the file itself. Items you haven’t checked are deleted after 7 days. | 原文件不保存。整理出来没核对的，7 天后删除。 |
| `u_old` | 上传：旧格式 | This is the old Excel format. Open it in Excel, save it as .xlsx, then upload that. | 这是旧版 Excel 格式。请用 Excel 打开，另存为 .xlsx 再上传。 |
| `u_long` | 上传：太长 | This has {n} pages. The limit is 20, so split it and upload the parts. | 这份有 {n} 页，最多 20 页。请拆成几份再上传。 |
| `u_failed` | 上传：没整理成 | We couldn’t read this one. Try again, or type it in yourself. | 这份没有整理出来。可以再传一次，或自己填。 |
| `u_doc` | 上传：旧的 Word | This is the old Word format. Open it in Word, save it as .docx, then upload that. | 这是旧版 Word 格式。请用 Word 打开，另存为 .docx 再上传。 |
| `u_macro` | 上传：带宏 | This file has macros. Save it as .docx or .xlsx, then upload that. | 这份文件带宏。请另存为 .docx 或 .xlsx 再上传。 |
| `u_locked` | 上传：有密码 | This file has a password. Save a copy without one, then upload that. | 这份文件有密码。请另存一份没有密码的再上传。 |
| `u_type` | 上传：别的种类 | We can only read PDF, .docx and .xlsx files. | 只能读 PDF、.docx 与 .xlsx。 |
| `u_big` | 上传：文件太大 | This file is over 10 MB. Split it and upload the parts. | 这份文件超过 10 MB。请拆成几份再上传。 |
| `u_words` | 上传：Word 太长 | This is over 60,000 characters. Split it and upload the parts. | 这份超过 6 万字。请拆成几份再上传。 |
| `u_rows` | 上传：Excel 太长 | This has {n} rows. The limit is 2,000, so split it and upload the parts. | 这份有 {n} 行，最多 2,000 行。请拆成几份再上传。 |
| `u_cut` | 上传：内容太多，没整理完 | There’s too much in this file. Split it and upload the parts. | 这份内容太多，没能整理完。请拆成几份再上传。 |
| `u_cut_page` | 上传：某一页内容太多（PDF） | There’s too much on page {n}. Split that page into two and upload the file again. | 第 {n} 页内容太多。请把这一页拆成两页，再上传一次。 |
| `u_cut_para` | 上传：某一段内容太多（Word） | Paragraph {n} is too long. Split it into shorter ones and upload the file again. | 第 {n} 段太长。请分成几段，再上传一次。 |
| `u_broken` | 上传：打不开 | We couldn’t open this file. | 这份文件读不了。 |
| `u_busy` | 上传：正忙 | Too many files are being read right now. Try again in a few minutes. | 现在忙，请稍后再传。 |
| `u_one` | 上传：自己的上一份还没整理完 | One file at a time. Wait for the last one to finish. | 一次只能整理一份，请等上一份完成。 |
| `u_day` | 上传：当天用完了 | You’ve uploaded 20 files today, which is the limit. Try again tomorrow. | 今天已经上传 20 份，到上限了。请明天再传。 |
| `u_gone` | 核对时：结果已经删除 | These items were already added or deleted. Upload the file again if you need them. | 整理结果已经处理过或删除了。还需要的话，请再上传一次。 |
| `u_remove` | 按钮：从名单去掉 | Remove | 去掉 |
| `rv_h` | 核对：标题 | Check what AI found in {file} | 核对「{file}」里整理出来的 |
| `rv_sub` | 核对：说明 | Only what you tick goes into your draft. | 勾选的才会放进草稿。 |
| `rv_how` | 核对：提醒 | AI can misread things. Check the prices, shown in yellow, against your file. | AI 可能看错。标黄的价钱，请对照原文件。 |
| `rv_scan` | 核对：扫描件，写在提醒后面 | This file is a scan or photo, so mistakes are more likely. Check small words after a price too, such as “from”. | 这份是扫描件或照片，更容易看错。价钱后面的小字也要看，例如「起」。 |
| `rv_total` | 核对：一共整理出几项（PDF） | {n} items found on {p} pages | {p} 页一共整理出 {n} 项 |
| `rv_total_doc` | 核对：一共整理出几项（Word，没有分页） | {n} items found | 一共整理出 {n} 项 |
| `rv_tally` | 核对：请数一数（PDF） | AI can miss items. Count each page of your file against these numbers. | AI 可能漏掉。请数一数原文件，每一页是不是这么多。 |
| `rv_tally_doc` | 核对：请数一数（Word） | AI can miss items. Look through your file for anything not listed here. | AI 可能漏掉。请看一看原文件，有没有不在下面的。 |
| `rv_n` | 核对：这一页几项 | {n} | {n} 项 |
| `rv_zero` | 核对：这一页一项也没有 | None | 没有 |
| `rv_price` | 核对：价钱在原文里找不到，已去掉 | We couldn’t find this price in your file, so we removed it. | 这个价钱在原文里找不到，已经去掉。 |
| `page` | 核对：第几页 | Page {n} | 第 {n} 页 |
| `para` | 核对：Word 的第几段 | Paragraph {n} | 第 {n} 段 |
| `rv_clash` | 核对：这一条与草稿矛盾 | Doesn’t match {where}, which says “{said}” If you tick this, you’ll choose which one is right. | 与「{where}」里的「{said}」不一致。勾选后要选哪个对。 |
| `rv_clash_new` | 核对：与同一份里的另一条矛盾 | Doesn’t match another item in this file, which says “{said}” If you tick this, you’ll choose which one is right. | 与这份文件里的另一条「{said}」不一致。勾选后要选哪个对。 |
| `rv_wait` | 核对：还在查矛盾 | Still checking these for conflicts… | 正在检查这些有没有矛盾… |
| `rv_cant` | 核对：查不了矛盾 | We couldn’t check these for conflicts. We’ll check again once they’re in your draft. | 没能检查这些有没有矛盾。放进草稿后会再查。 |
| `rv_over` | 核对：加起来太多，没查矛盾 | With these, your draft would be over 120 KB, so we haven’t checked for conflicts. Cut it down and we’ll check. | 加上这些会超过 120 KB，所以没有检查矛盾。精简后会自动检查。 |
| `rc_h` | 核对：勾了有矛盾的那一条，标题 | Which one’s right? | 哪个对？ |
| `rc_sub` | 核对：勾了有矛盾的那一条，说明 | What you choose goes into your draft with the rest. | 选好的会和其他勾选的一起放进草稿。 |
| `rc_now` | 核对：草稿里原来的 | In your draft | 草稿里的 |
| `rc_new` | 核对：文件里的 | In this file | 这份文件里的 |
| `rc_other` | 核对：同一份文件里的另一条 | Also in this file | 这份文件里的另一条 |
| `rv_count` | 核对：勾了几条 | {a} of {b} ticked. | 已勾选 {a} 条，共 {b} 条。 |
| `rv_none` | 按钮：全部不要 | Discard all | 全部不要 |
| `rv_add0` | 按钮：放进草稿，一条都没勾 | Add to draft | 放进草稿 |
| `rv_add` | 按钮：放进草稿 | Add {n} to draft | 把 {n} 条放进草稿 |
| `x_h` | Excel：标题 | Match the columns in {file} | 选「{file}」每一列是什么 |
| `x_sub` | Excel：说明 | Prices are copied cell by cell. AI doesn’t rewrite them. | 价钱逐格照抄，AI 不会改写。 |
| `x_hidden` | Excel：有东西没读 | Not imported: {n} hidden sheets, rows or columns, and {m} formulas with no saved result. | 没有读：隐藏的表、行、列共 {n} 个，没有结果的公式 {m} 格。 |
| `x_sheet` | Excel：哪一张表 | Sheet | 工作表 |
| `x_col` | Excel：文件里的列名 | Column “{name}” | 「{name}」这一列 |
| `x_name` | Excel：当作名称 | Name | 名称 |
| `x_type` | Excel：当作分类 | Category | 分类 |
| `x_price` | Excel：当作价钱 | Price | 价钱 |
| `x_skip` | Excel：不要这一列 | Don’t import | 不导入 |
| `x_shown` | Excel：看到几行 | First {a} of {b} rows | 共 {b} 行，这里是前 {a} 行 |
| `x_append` | Excel：加到后面 | Add to what’s there | 加到后面 |
| `x_append_sub` | Excel：加到后面，说明 | Keeps everything you already have. | 原来的都保留。 |
| `x_replace` | Excel：换掉全部 | Replace everything | 换掉全部商品 |
| `x_replace_sub` | Excel：换掉全部，说明 | Removes the {n} items in your draft first. | 先去掉草稿里原有的 {n} 项。 |
| `x_go` | 按钮：导入 | Import {n} | 导入 {n} 项 |
| `x_full` | 导入：加进去以后超过 500 项 | Nothing was imported. You’d have {n} items, and the limit is 500. | 没有导入。加进去会有 {n} 项，最多 500 项。 |
| `i_clash` | 矛盾：说明 | AI checks everything again each time you change something. Tell it which one is right. | 每次改动后，AI 都会把全部资料重查一遍。请告诉它哪个对。 |
| `k_title` | 矛盾：哪两块之间 | {a} and {b} don’t match | 「{a}」与「{b}」不一致 |
| `k_title_same` | 矛盾：同一块里的两条 | Two entries in {a} don’t match | 「{a}」里有两条不一致 |
| `k_typed` | 矛盾：手工填的 | {where} · typed by {name} | {where} · {name} 填的 |
| `k_file` | 矛盾：来自文件 | {file}, page {n} | {file} 第 {n} 页 |
| `k_para` | 矛盾：来自 Word | {file}, paragraph {n} | {file} 第 {n} 段 |
| `k_excel` | 矛盾：来自 Excel，只写文件名 | {file} | {file} |
| `k_use` | 按钮：用这一条 | Use this one | 用这一条 |
| `k_both` | 按钮：两条都对 | Both are right | 两条都对 |
| `k_not` | 按钮：其实不矛盾 | Not a conflict | 其实不矛盾 |
| `k_both_h` | 两条都对：标题 | When does each one apply? | 各自是什么情况？ |
| `k_both_sub` | 两条都对：说明 | Write it out so AI knows which to tell the customer. | 写清楚，AI 才知道该对顾客说哪一个。 |
| `k_both_text` | 两条都对：输入框 | What AI should say | AI 应该怎么说 |
| `k_both_where` | 两条都对：改到哪里 | This replaces the sentence in both places. | 两个地方的那一句都会换成这句。 |
| `k_none` | 没有矛盾：标题 | No conflicts | 没有发现矛盾 |
| `k_none_sub` | 没有矛盾：说明 | AI can miss some, so try a few questions before you publish. | AI 可能漏看，发布前最好试聊几句。 |
| `k_cant` | 查不了：标题 | We couldn’t check for conflicts | 没能检查矛盾 |
| `k_cant_sub` | 查不了：说明 | Your draft is saved. Try again later, or publish without the check. | 草稿已经保存。可以稍后再查，也可以不查就发布。 |
| `t_only` | 试聊：只有自己看得到 | Only you can see this. | 用草稿回答，只有你看得到。 |
| `t_again` | 按钮：重新开始 | Start over | 重新开始 |
| `t_empty` | 试聊：还没开始，标题 | Ask what a customer would ask | 像顾客那样问一句 |
| `t_empty_sub` | 试聊：还没开始，说明 | If an answer’s wrong, you can fix it right here. | 答得不对，可以当场改。 |
| `t_ask` | 试聊：输入框 | Ask a question | 问一个问题 |
| `t_send` | 按钮：发送 | Send | 发送 |
| `t_wait` | 试聊：在等回答 | AI is typing… | AI 正在回答… |
| `t_bad` | 试聊：没答出来 | No answer this time. Send it again. | 这次没有答出来，请再发一次。 |
| `t_busy` | 试聊：正忙 | Busy right now. Send it again in a moment. | 现在忙，请稍后再发。 |
| `t_day` | 试聊：当天用完了 | You’ve asked 200 questions today, which is the limit. Try again tomorrow. | 今天已经问了 200 句，到上限了。请明天再试。 |
| `t_pass` | 试聊：转给同事 | This is where AI would pass the chat to a colleague. | 真的对话到这里会转给同事。 |
| `t_changed` | 试聊：资料改过了 | Your info has changed since this chat began. | 资料已经改过，这段对话用的是旧的。 |
| `t_differs` | 试聊：与真的有什么不同 | No photos, voice, system lookups, customer names or past chats here. In website chat, AI shows a WhatsApp button instead of passing the chat on. | 这里不能发图片和语音，不能查系统，也没有顾客的名字与旧对话。网站聊天不会转给同事，而是请顾客按 WhatsApp 按钮。 |
| `wrong` | 按钮：答得不对 | Wrong answer? | 答得不对？ |
| `fx_h` | 改回答：标题 | What should AI have said? | 应该怎么回答？ |
| `fx_sub` | 改回答：说明 | We’ll add this to Questions in your draft. | 会加进草稿的「常见问题」。 |
| `fx_q` | 改回答：问 | Question | 问题 |
| `fx_a` | 改回答：答 | Right answer | 正确的回答 |
| `fx_go` | 按钮：保存并再问一次 | Save and ask again | 保存并再问一次 |
| `p_h` | 发布：标题 | Publish these changes? | 发布这些改动？ |
| `p_sub` | 发布：说明 | Customers get them within a few seconds, even mid-chat. | 几秒内生效，正在聊的顾客也会用新的。 |
| `p_hint` | 发布：提醒 | {n} items have no price. You can still publish. | 有 {n} 项没有价钱，仍然可以发布。 |
| `p_hint_hours` | 发布：提醒，没写营业时间 | You haven’t added opening hours. You can still publish. | 没有写营业时间，仍然可以发布。 |
| `p_hint_reach` | 发布：提醒，没写联系方式 | You haven’t added a phone or email. You can still publish. | 没有写电话或邮箱，仍然可以发布。 |
| `p_first` | 发布：第一次，代替改动名单 | This replaces what Acuven set up, so we can’t list the changes one by one. | 上一版由 Acuven 设好，无法逐条比较。 |
| `p_all_new` | 发布：从来没发布过，代替改动名单 | This is your first version. Customers will get everything in your draft. | 这是第一版，草稿里的全部内容都会给顾客用。 |
| `p_go` | 按钮：确认发布 | Publish now | 确认发布 |
| `d_new` | 改动：多了 | Added | 新增 |
| `d_changed` | 改动：改了 | Changed | 修改 |
| `d_gone` | 改动：少了 | Removed | 去掉 |
| `p_no_h` | 还不能发布：标题 | Not ready to publish | 还不能发布 |
| `p_no_sub` | 还不能发布：说明 | Sort these out first: | 先处理这几件： |
| `p_no_clash` | 还不能发布：有矛盾 | {n} conflicts to sort out | {n} 处矛盾没有处理 |
| `p_no_wait` | 还不能发布：还在查矛盾 | Still checking for conflicts | 还在检查矛盾 |
| `p_no_empty` | 还不能发布：商品、问题、规定都没有 | Add at least one product, question or policy | 至少填一项商品、问题或规定 |
| `p_no_long` | 还不能发布：资料太多 | It comes to {n} KB. The limit is 120. | 资料有 {n} KB，最多 120 KB |
| `p_no_name` | 还不能发布：没有公司名 | Company name is missing | 没有填公司名 |
| `go_fix` | 按钮：去处理 | Go there | 去处理 |
| `p_cant` | 发布：没查过矛盾 | AI hasn’t checked this for conflicts. Customers could get two different answers. | AI 没有查过矛盾，顾客可能听到两种不同的答案。 |
| `p_cant_ok` | 发布：没查过，确认 | Publish without the check | 我知道没有查过，仍然发布 |
| `p_done` | 发布好了 | Published. Customers now get version {v}. | 已发布，顾客现在用的是第 {v} 版。 |
| `i_versions` | 版本：说明 | We keep the last 20. Going back takes effect right away. | 保留最近 20 版。退回后立刻生效。 |
| `ver` | 版本：第几版 | Version {n} | 第 {n} 版 |
| `ver_now` | 版本：现在用的 | Live | 使用中 |
| `ver_by` | 版本：谁、什么时候 | Published by {name}, {time} | {name} 发布，{time} |
| `ver_acuven` | 版本：Acuven 的人发布的 | Published by Acuven staff, {time} | Acuven 人员发布，{time} |
| `ver_went` | 版本：退回产生的 | {name} went back to version {n}, {time} | {name} 退回到第 {n} 版，{time} |
| `ver_rebuilt` | 版本：Acuven 更新了写法，资料没变 | Updated by Acuven, {time}. Your info didn’t change. | Acuven 更新，{time}。资料没有变。 |
| `ver_import` | 版本：交接时的那份 | What was live before you took over, {time}. You can go back to it, but not edit it. | 改由你们管理之前的那一份，{time}。可以退回，不能修改。 |
| `ver_unchecked` | 版本：发布时没查过矛盾 | Not checked for conflicts | 发布时没有查过矛盾 |
| `ver_look` | 按钮：看这一版 | View | 查看 |
| `vv_sub` | 看一版：说明 | This is the info published in this version. To change it, edit your draft. | 这是这一版发布的资料。要修改请改草稿。 |
| `ver_back` | 按钮：退回这一版 | Go back to this | 退回这一版 |
| `rs_h` | 退回：标题 | Go back to version {n}? | 退回第 {n} 版？ |
| `rs_sub` | 退回：说明 | Customers get it within a few seconds. Your draft stays as it is. | 几秒内生效。你的草稿不会变。 |
| `rs_go` | 按钮：确认退回 | Go back | 确认退回 |
| `over` | 资料太多 | This comes to {n} KB. Cut it to 120 KB to try it, check for conflicts or publish. | 资料有 {n} KB。精简到 120 KB 以内，才能试聊、检查矛盾和发布。 |
| `e_h` | 第一次进来：标题 | Give AI something to go on | 先给 AI 一些资料 |
| `e_sub` | 第一次进来：说明 | It only answers from what’s here. When it doesn’t know, it says so. | AI 只照这里的资料回答，没有写的会说不知道。 |
| `e_or` | 第一次进来：或者 | No files handy? | 手边没有文件？ |
| `e_type` | 按钮：自己填 | Fill it in yourself | 自己填写 |
| `bad_h` | 读不出：标题 | We couldn’t load your AI info | AI 资料没有读出来 |
| `bad_sub` | 读不出：说明 | Try again in a moment. | 请稍后再试。 |
| `off_h` | 开着页面时，这一页被关掉了 | AI info isn’t available right now | 暂时不能使用 AI 资料 |
| `off_sub` | 同上，说明 | AI keeps answering customers as before. Contact Acuven if you need to change something. | AI 照常回答顾客。需要修改请联系 Acuven。 |
| `lim` | 改商品：限制类别 | Restricted item? | 限制类别 |
| `lim_hint` | 改商品：限制类别，说明 | AI can’t help sell some things, so we need to know. | 有些东西 AI 不能帮忙卖，所以每一项都要选。 |
| `lim_pick` | 限制类别：弹窗里还没选 | Choose one | 请选择 |
| `lim_none` | 限制类别：不受限制 | Not restricted | 不受限制 |
| `lim_health` | 限制类别：奶粉、保健品 | Infant formula or supplements | 奶粉、保健品 |
| `lim_alcohol` | 限制类别：酒 | Alcohol | 酒 |
| `lim_otc` | 限制类别：非处方药 | Over-the-counter medicine | 非处方药 |
| `lim_tobacco` | 限制类别：烟、电子烟 | Tobacco or vapes | 烟、电子烟 |
| `lim_rx` | 限制类别：处方药 | Prescription medicine | 处方药 |
| `lim_health_sub` | 选了奶粉、保健品：格子下面 | AI only gives the name and price. It won’t mention the details, so it can’t make health claims. | AI 只说名称和价钱，不会提「说明」里写的，以免说成功效。 |
| `lim_off_sub` | 选了酒或非处方药、还没打开：格子下面（Acuven 没开放或封锁的，写 `lic_wait`） | AI won’t mention this until you confirm your licence. | 确认牌照之后，AI 才会提到这一项。 |
| `lim_no` | 选了烟、电子烟、处方药：格子下面，存不了 | AI can’t help sell this, so it can’t be added. | AI 不能帮忙卖这类东西，所以不能放进来。 |
| `lim_unset` | 名单上、核对页：这一项还没选 | Choose a restriction | 还没选限制类别 |
| `lim_look` | 名单上：看起来像受限制的 | Looks like {what}. Check it. | 看起来像{what}，请看一下 |
| `lim_todo` | 商品上面：还有几项没选 | {n} items still need a restriction. You can’t publish until they’re done. | 还有 {n} 项没选限制类别，选完才能发布。 |
| `lim_todo_look` | 商品上面：没选的里有几项像受限制的 | {n} of them look restricted, so check those yourself. | 其中 {n} 项看起来受限制，要逐项看。 |
| `lim_rest` | 按钮：其余都不受限制 | Mark the other {n} as not restricted | 其余 {n} 项都不受限制 |
| `lim_show` | 按钮：只看还没选的 | Show them | 只看这些 |
| `x_limit` | Excel：当作限制类别 | Restricted item? | 限制类别 |
| `x_limit_hint` | Excel：没有一列是限制类别 | No column for restricted items? That’s fine, you can choose after importing. | 没有写限制类别的那一列也可以，导入后再选。 |
| `x_done` | Excel：导入好了 | {n} items are in your draft. | 已把 {n} 项放进草稿。 |
| `x_refused` | Excel：没收的那几行 | {n} rows weren’t imported, because AI can’t help sell tobacco, vapes or prescription medicine: | 有 {n} 行没有导入，因为 AI 不能帮忙卖烟、电子烟和处方药： |
| `x_row` | Excel：没收的一行 | Row {n}: {name} | 第 {n} 行：{name} |
| `rv_no` | 核对：看起来是烟、电子烟或处方药，勾不了 | This looks like {what}, which AI can’t help sell. If that’s wrong, edit it. | 这看起来是{what}，AI 不能帮忙卖。如果看错了，请按「修改」。 |
| `lic_off` | 商品上面：有酒，还没打开 | You have {n} alcohol items. AI won’t mention them until you confirm your licence. | 有 {n} 项酒类。确认牌照之后，AI 才会提到。 |
| `lic_off_otc` | 商品上面：有非处方药，还没打开 | You have {n} over-the-counter medicines. AI won’t mention them until you confirm your licence. | 有 {n} 项非处方药。确认牌照之后，AI 才会提到。 |
| `lic_open` | 按钮：确认牌照 | Confirm licence | 确认牌照 |
| `lic_on` | 商品上面：酒已经打开 | AI can talk about alcohol · {name}, {time} | AI 可以介绍酒类 · {name}，{time} |
| `lic_on_otc` | 商品上面：非处方药已经打开 | AI can talk about over-the-counter medicine · {name}, {time} | AI 可以介绍非处方药 · {name}，{time} |
| `lic_close` | 按钮：关掉 | Turn off | 关掉 |
| `lic_h` | 确认牌照：标题，酒 | Let AI talk about alcohol | 让 AI 介绍酒类 |
| `lic_h_otc` | 确认牌照：标题，非处方药 | Let AI talk about over-the-counter medicine | 让 AI 介绍非处方药 |
| `lic_sub` | 确认牌照：说明 | We’ll record your name and today’s date. It takes effect the next time you publish. | 会记下你的名字和今天的日期，下次发布起生效。 |
| `lic_no` | 确认牌照：牌照种类与编号 | Licence type and number | 牌照种类与编号 |
| `lic_no_hint` | 确认牌照：牌照，说明 | If you don’t need a licence for this, say why. | 如果不需要牌照，请写明原因。 |
| `lic_tick` | 确认牌照：声明，酒 | We’re allowed to sell alcohol, and we don’t sell to anyone under 21. | 我们可以合法卖酒，并且不卖给未满 21 岁的人。 |
| `lic_tick_otc` | 确认牌照：声明，非处方药 | We’re allowed to sell these medicines, and we don’t sell to anyone under 18. | 我们可以合法卖这些药，并且不卖给未满 18 岁的人。 |
| `lic_go` | 按钮：确认打开 | Confirm | 确认 |
| `lic_stop_h` | 关掉：标题，酒 | Stop AI talking about alcohol? | 不让 AI 介绍酒类？ |
| `lic_stop_h_otc` | 关掉：标题，非处方药 | Stop AI talking about over-the-counter medicine? | 不让 AI 介绍非处方药？ |
| `lic_stop_sub` | 关掉：说明 | This takes effect within a few seconds. You don’t need to publish. | 几秒内生效，不用发布。 |
| `p_no_lim` | 还不能发布：没选限制类别 | {n} items need a restriction | {n} 项没选限制类别 |
| `p_no_look` | 还不能发布：像受限制的还没看过 | {n} items look restricted and need checking | {n} 项看起来受限制，还没看过 |
| `p_hint_off` | 发布：提醒，酒或非处方药还没打开（Acuven 没开放或封锁的，写 `lic_wait`） | AI won’t mention {n} items until you confirm your licence. You can still publish. | 有 {n} 项要先确认牌照 AI 才会提到，仍然可以发布。 |
| `rs_handed` | 退回：交接来的那一版，限制类别用不上 | This version came from Acuven, so restrictions on items don’t apply to it. | 这一版由 Acuven 设好，限制类别对它不起作用。 |
| `lic_wait` | 商品上面：有酒或非处方药，但 Acuven 还没开放或已经封锁 | AI can’t talk about {what} right now. Contact Acuven if you need this. | AI 暂时不能介绍{what}。需要的话请联系 Acuven。 |
| `lic_stop_handed` | 关掉：现在用的是没有逐条资料的那种版本，代替说明 | Customers are still getting what Acuven set up, so this won’t change it. It applies once you publish your own. | 顾客现在用的还是 Acuven 设好的资料，关掉不影响它。发布你自己的资料以后才算数。 |
| `lic_bad` | 确认牌照、关掉：没有存成功，写在按钮旁 | That didn’t go through. Try again. | 没有成功，请再试一次。 |
| `d_lic` | 发布：改动名单，刚确认了牌照 | AI starts mentioning {what} ({n} items) | AI 开始提到{what}（{n} 项） |

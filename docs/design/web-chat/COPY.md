# 网页聊天窗口的文案

英文是主稿，也是默认语言；中文与马来文按意思写，不逐句对译。**马来文还没有请懂的人看过，生产上线前要看一遍。**

| 键 | 出现在哪里 | English | 中文 | Bahasa Melayu |
| --- | --- | --- | --- | --- |
| `launch` | 按钮；手机上只有图标，这几个字给读屏。也是 `opening`、`off` 与 iframe 的读屏名字 | Chat with us | 在线咨询 | Sembang dengan kami |
| `opening` | 打开中 | Opening chat… | 正在打开… | Membuka sembang… |
| `off` | 现在用不了、对话中途停用：标题 | Chat isn’t available right now | 在线咨询暂时用不了 | Sembang tidak tersedia buat masa ini |
| `off2` | 同上：下一行 | Please try again later. | 请稍后再试。 | Sila cuba lagi nanti. |
| `close` | 关闭（读屏） | Close chat | 关闭窗口 | Tutup sembang |
| `role` | 机器人名字下面 | AI assistant | AI 助理 | Pembantu AI |
| `person` | 顶上那一条 | Talk to a person on WhatsApp | 到 WhatsApp 找真人 | Hubungi staf kami di WhatsApp |
| `end` | 页头：结束；确认框里的主按钮 | End chat | 结束对话 | Tamat |
| `type` | 输入框的提示 | Type your question | 输入您的问题 | Taip soalan anda |
| `send` | 发送（读屏） | Send | 发送 | Hantar |
| `notice` | 输入框上方的小字 | AI answers can be wrong. Please don’t send passwords, ID or card numbers. | 由 AI 回答，可能出错。请不要发送密码、证件号或银行卡号。 | Jawapan AI mungkin silap. Jangan hantar kata laluan, nombor IC atau nombor kad. |
| `privacy` | 小字后面的链接 | Privacy policy | 隐私政策 | Dasar privasi |
| `typing` | 正在回答（读屏） | Writing a reply | 正在回答 | Sedang menulis jawapan |
| `go` | 按钮：到 WhatsApp | Continue on WhatsApp | 到 WhatsApp 继续 | Teruskan di WhatsApp |
| `failed` | 没发出去 | That didn’t go through. | 没有发出去。 | Mesej tidak dapat dihantar. |
| `retry` | 按钮：重试 | Try again | 重试 | Cuba lagi |
| `lost` | 刷新或再打开时，旧对话没取回来 | We couldn’t load your earlier messages. | 之前的对话没有加载出来。 | Mesej terdahulu tidak dapat dimuatkan. |
| `slow` | 一分钟内发太多 | You’re sending messages too quickly. Wait a minute, then try again. | 发得太快了，请过一分钟再试。 | Mesej dihantar terlalu cepat. Tunggu seminit, kemudian cuba lagi. |
| `unsent` | 到当天上限，或后来又发了别的：那句话下面 | Not sent | 未发送 | Tidak dihantar |
| `limit` | 到当天上限：说明 | We’ve reached today’s chat limit. You can still reach us on WhatsApp. | 今天的在线咨询已到上限，您仍可以到 WhatsApp 找我们。 | Had sembang hari ini sudah dicapai. Anda masih boleh hubungi kami di WhatsApp. |
| `fresh` | 对话过期，自动开了新的 | Your last chat has ended, so this is a new one. | 上一段对话已结束，这是新的对话。 | Sembang sebelum ini sudah tamat. Ini sembang baharu. |
| `sure` | 确认结束：标题 | End this chat? | 结束这段对话？ | Tamatkan sembang ini? |
| `sure2` | 确认结束：说明 | You won’t be able to see it here again. We keep a record of the conversation. | 结束后，这里就看不到了。我们会保留对话记录。 | Anda tidak akan dapat melihatnya di sini lagi. Kami menyimpan rekod perbualan ini. |
| `keep` | 确认结束：不结束 | Keep chatting | 继续聊 | Teruskan sembang |
| `human` | 访客说要找真人时的固定回答，由后端给 | You can talk to our team on WhatsApp. They won’t see this chat there, so please tell them what you need. | 您可以到 WhatsApp 找我们的同事。那边看不到这里的对话，请在那边再说一下您的需求。 | Anda boleh hubungi pasukan kami di WhatsApp. Mereka tidak nampak sembang ini, jadi sila beritahu mereka apa yang anda perlukan. |

不在表里的：机器人的名字、开场白、快捷问题与 AI 的回答都来自机器人的资料，画板里的只是示例。

## 确认卡与会员身份

哪一句用在哪里，见 [README](README.md)「确认卡与会员身份」一节。马来文同样还没有请懂的人看过。

| 键 | 出现在哪里 | English | 中文 | Bahasa Melayu |
| --- | --- | --- | --- | --- |
| `check` | 确认卡：还没按 | Please check | 请核对 | Sila semak |
| `valid` | 同上：按钮上方 | Valid for 10 minutes. | 10 分钟内有效。 | Sah selama 10 minit. |
| `confirm` | 按钮：确认 | Confirm | 确认 | Sahkan |
| `cancel` | 按钮：取消 | Cancel | 取消 | Batal |
| `sending` | 正在提交 | Submitting… | 正在提交… | Sedang dihantar… |
| `pending` | 已提交，等后台 | Submitted, waiting for our team | 已提交，等工作人员确认 | Dihantar, menunggu staf kami |
| `pending2` | 同上：说明，会员看的 | The result will show here. If you close the chat, sign in and open it again later to see it. | 有结果会显示在这里。关掉窗口也没关系，之后登录网站再打开就看得到。 | Keputusan akan dipaparkan di sini. Jika anda tutup sembang, log masuk dan buka semula nanti untuk melihatnya. |
| `pending3` | 同上，没有登录的访客：换掉 `pending2` | The result will show here, in this chat. | 有结果会显示在这段对话里。 | Keputusan akan dipaparkan di sini, dalam sembang ini. |
| `done` | 办好了 | Done | 已办好 | Selesai |
| `refused` | 没办成 | This couldn’t be done | 没有办成 | Tidak dapat dilakukan |
| `refused2` | 同上：说明 | Nothing was changed. To try again, just ask again. | 什么都没有改动。想再办，请再说一次。 | Tiada apa-apa diubah. Untuk cuba lagi, minta sekali lagi. |
| `changed` | 按之前内容变了 | Details changed, nothing was submitted | 内容有变，没有提交 | Butiran berubah, tiada apa-apa dihantar |
| `changed2` | 同上：说明 | Please ask again and we’ll check the latest details. | 请再说一次，我们会照最新的内容重新核对。 | Sila minta sekali lagi dan kami akan semak butiran terkini. |
| `shut` | 这一项停用了 | Not available now, nothing was submitted | 现在办不了，没有提交 | Tidak tersedia sekarang, tiada apa-apa dihantar |
| `shut2` | 同上：说明 | Please try again later, or talk to a person on WhatsApp. | 请稍后再试，或到 WhatsApp 找真人。 | Sila cuba lagi nanti, atau hubungi staf kami di WhatsApp. |
| `expired` | 十分钟没按 | Expired, nothing was submitted | 已过期，没有提交 | Tamat tempoh, tiada apa-apa dihantar |
| `again` | 过期、后台过期：说明 | If you still want this, just ask again. | 还想办的话，请再说一次。 | Jika masih mahu, minta sekali lagi. |
| `cancelled` | 取消，或被新卡取代 | Cancelled, nothing was submitted | 已取消，没有提交 | Dibatalkan, tiada apa-apa dihantar |
| `unsure` | 不确定 | We’re not sure this was submitted | 不确定有没有提交成功 | Kami tidak pasti ini telah dihantar |
| `unsure2` | 同上：说明 | Please don’t ask for it again yet. Check again first. | 请先不要重新申请，按「再查一次」。 | Jangan minta semula dahulu. Semak semula dulu. |
| `recheck` | 按钮：再查一次 | Check again | 再查一次 | Semak semula |
| `checking` | 正在再查 | Checking… | 正在查… | Sedang menyemak… |
| `still` | 再查了还是不确定，或没查成：换掉 `unsure2` | Still not sure. Wait a few minutes, then check again. | 还是不确定。请过几分钟再查一次。 | Masih tidak pasti. Tunggu beberapa minit, kemudian semak semula. |
| `late` | 过了 23 小时仍不确定，或这一项已停用、不能再查：换掉 `unsure2` | Please ask our team on WhatsApp whether it went through. | 请到 WhatsApp 问我们的同事，有没有提交成功。 | Sila tanya staf kami di WhatsApp sama ada ia berjaya dihantar. |
| `approved` | 后台批准 | Approved | 已批准 | Diluluskan |
| `rejected` | 后台拒绝 | Not approved | 没有批准 | Tidak diluluskan |
| `lapsed` | 对方说申请过期 | The request expired before it was approved | 申请过期了，没有办理 | Permohonan tamat tempoh sebelum diluluskan |
| `notsent` | 按了「确认」但没送出：卡下面 | Not submitted. Please press Confirm again. | 没有提交上去，请再按一次「确认」。 | Tidak dihantar. Sila tekan Sahkan sekali lagi. |
| `slowcard` | 按得太快：卡下面 | Too many tries. Wait a minute, then press Confirm again. | 太频繁了，请过一分钟再按「确认」。 | Terlalu kerap. Tunggu seminit, kemudian tekan Sahkan semula. |
| `notcancelled` | 按「取消」没成功：卡下面 | Not cancelled yet. Please press Cancel again. Nothing is submitted unless you press Confirm. | 还没有取消，请再按一次「取消」。不按「确认」就不会提交。 | Belum dibatalkan. Sila tekan Batal sekali lagi. Tiada apa-apa dihantar selagi anda tidak tekan Sahkan. |
| `offline` | 按「确认」之后断网，还问不到状态 | No connection, we can’t tell if this was submitted | 网络断了，还不知道有没有提交 | Tiada sambungan, belum pasti sama ada dihantar |
| `offline2` | 同上：说明 | Check your connection, then try again. It won’t be submitted twice. | 请检查网络后重试，不会重复提交。 | Semak sambungan anda, kemudian cuba lagi. Ia tidak akan dihantar dua kali. |
| `news` | 再打开时，之前的申请有结果 | There’s an update on your request. | 您之前的申请有结果了。 | Ada kemas kini tentang permohonan anda. |
| `verify` | 打开窗口，核对是谁 | Checking it’s you… | 正在核对您的身份… | Mengesahkan identiti anda… |
| `noid` | 核对不了：标题 | We can’t confirm it’s you right now | 暂时确认不了您的身份 | Kami tidak dapat mengesahkan identiti anda sekarang |
| `noid2` | 同上：说明 | Your chat is still here. Try again, or refresh the page. | 对话还在。请重试，或刷新网页。 | Sembang anda masih ada. Cuba lagi, atau muat semula halaman. |
| `signed` | 登录后另开一段 | You’re signed in, so this is a new chat. | 您已登录，这是新的对话。 | Anda telah log masuk, jadi ini sembang baharu. |
| `ask` | 出卡时的固定回答，由后端给 | Please check the details below. Nothing is submitted until you press Confirm. | 请核对下面的内容，按「确认」才会提交。 | Sila semak butiran di bawah. Tiada apa-apa dihantar sehingga anda tekan Sahkan. |
| `one` | 同上，访客一次要办几件：接在 `ask` 后面，由后端给 | I can only do one at a time. Ask me for the rest after this one. | 一次只能办一件，其余的请办完这件再说。 | Saya hanya boleh buat satu pada satu masa. Minta yang lain selepas ini. |
| `wait` | 上一次还在提交，又来申请：由后端给 | Your last request is still being submitted. Please wait a moment. | 上一次的申请还在提交，请稍等。 | Permohonan terakhir anda masih dihantar. Sila tunggu sebentar. |
| `first` | 上一次还不确定，又来申请：由后端给 | We’re still not sure your last request went through. Please press Check again below first. | 上一次的申请还不确定有没有提交成功，请先按下面的「再查一次」。 | Kami masih tidak pasti permohonan terakhir anda telah dihantar. Sila tekan Semak semula di bawah dahulu. |
| `unfinished` | 查到一半时间用完了：由后端给 | I couldn’t finish checking this time. Please ask me again. | 这次没查完，请再问一次。 | Saya tidak sempat menyemak kali ini. Sila tanya sekali lagi. |

不在表里的：卡中间的内容、横线下面的那句话都是业务系统给的，画板里的只是示例。

## 填联系方式

哪一句用在哪里，见 [README](README.md)「填联系方式」一节。「取消」「确认」「正在查…」「请核对」「10 分钟内有效」用上一节的。马来文同样还没有请懂的人看过。

| 键 | 出现在哪里 | English | 中文 | Bahasa Melayu |
| --- | --- | --- | --- | --- |
| `askform` | 出表时的固定回答，由后端给 | Please fill in your contact details below. Nothing is submitted yet. You can check everything on the next step. | 请在下面填联系方式。现在还没有提交，下一步会请您核对。 | Sila isi butiran hubungan anda di bawah. Belum ada apa-apa dihantar. Anda boleh semak semuanya di langkah seterusnya. |
| `fill` | 表：顶上一行 | Your contact details | 请填联系方式 | Butiran hubungan anda |
| `fname` | 栏：称呼 | Name | 称呼 | Nama |
| `fphone` | 栏：电话 | Phone | 电话 | Telefon |
| `femail` | 栏：电邮 | Email | 电邮 | E-mel |
| `either` | 电邮下面的小字 | Give us a phone number, an email, or both. | 电话和电邮至少填一样。 | Beri nombor telefon, e-mel, atau kedua-duanya. |
| `faddr` | 栏：地址 | Address | 地址 | Alamat |
| `faddropt` | 栏：地址，对方说可填的：换掉 `faddr` | Address (optional) | 地址（可不填） | Alamat (pilihan) |
| `addrnote` | 地址可填的：地址上面的小字 | If you don’t want to give an address, leave all of these blank. | 不想留地址的话，下面几栏都留空就行。 | Jika tidak mahu beri alamat, biarkan semua ruangan di bawah kosong. |
| `faddr2` | 栏：地址第二行 | Unit, floor or building (optional) | 单位、楼层或大厦（可不填） | Unit, tingkat atau bangunan (pilihan) |
| `fpost` | 栏：邮编 | Postcode (optional) | 邮编（可不填） | Poskod (pilihan) |
| `ftown` | 栏：城镇 | Town or city | 城镇 | Bandar |
| `fstate` | 栏：州属 | State | 州属 | Negeri |
| `pick` | 州属还没选 | Choose a state | 请选择 | Pilih negeri |
| `use` | 表最下面的小字 | We’ll only use this to contact you about this request. We keep a record of it. To have it deleted, message us on WhatsApp. | 只用来联系您谈这件事。我们会保存这份资料，想删除请到 WhatsApp 告诉我们。 | Kami hanya gunakan butiran ini untuk menghubungi anda tentang permintaan ini. Kami menyimpan rekodnya. Untuk memadamnya, hubungi kami di WhatsApp. |
| `next` | 按钮：下一步 | Next | 下一步 | Seterusnya |
| `need` | 必填的空着：那一栏下面 | Please fill this in. | 请填这一栏。 | Sila isi ruangan ini. |
| `needone` | 电话与电邮都空着：电话下面 | Please give a phone number or an email. | 请填电话或电邮，至少一样。 | Sila beri nombor telefon atau e-mel. |
| `badphone` | 电话写法不对 | Please check the number. If it isn’t Malaysian, start with + and the country code. | 请检查号码。外国号码请从 + 和国家码写起。 | Sila semak nombor ini. Untuk nombor luar Malaysia, mulakan dengan + dan kod negara. |
| `bademail` | 电邮写法不对 | Please check the email address. | 请检查电邮地址。 | Sila semak alamat e-mel. |
| `noid3` | 称呼或地址里像证件号或卡号 | Please don’t put ID or card numbers here. | 请不要在这里填证件号或银行卡号。 | Jangan masukkan nombor IC atau nombor kad di sini. |
| `formfail` | 按「下一步」没成功：卡下面 | That didn’t work. Please press Next again. Nothing is submitted yet. | 没有成功，请再按一次「下一步」。还没有提交。 | Tidak berjaya. Sila tekan Seterusnya sekali lagi. Belum ada apa-apa dihantar. |
| `slowform` | 按「下一步」太快：卡下面 | Too many tries. Wait a minute, then press Next again. Nothing is submitted yet. | 太频繁了，请过一分钟再按「下一步」。还没有提交。 | Terlalu kerap. Tunggu seminit, kemudian tekan Seterusnya semula. Belum ada apa-apa dihantar. |
| `heldform` | 按「下一步」时，上一次的申请还没有结论：卡下面 | An earlier request is still unclear. Please check that one first. | 上一次的申请还没有结论，请先看那一张。 | Permohonan terdahulu masih belum pasti. Sila semak yang itu dahulu. |
| `changedform` | 按「确认」时，内容已在别处改过：卡下面 | These details were changed. Please check them, then press Confirm again. | 内容改过了，请再核对，然后按「确认」。 | Butiran ini telah diubah. Sila semak, kemudian tekan Sahkan semula. |
| `share` | 核对的卡：按钮上方，后面接 `valid` | When you press Confirm, the details above go to our team. | 按「确认」后，会把上面的内容交给我们的同事。 | Apabila anda tekan Sahkan, butiran di atas dihantar kepada staf kami. |
| `edit` | 按钮：修改 | Edit | 修改 | Ubah |
| `sent` | 这类卡办好了：换掉 `done`；后端存进对话的也是它 | Sent to our team | 已交给我们的同事 | Dihantar kepada staf kami |
| `ref` | 同上：编号，后面接编号 | Reference: | 编号： | Rujukan: |
| `capped` | 当天提交的次数到上限；按钮用 `go` | We’ve reached today’s limit for requests. You can still reach us on WhatsApp. | 今天提交的次数已到上限，您仍可以到 WhatsApp 找我们。 | Had permintaan hari ini sudah dicapai. Anda masih boleh hubungi kami di WhatsApp. |

州属的选单照名字的字母排；英文与马来文同名，英文的 `MY-07` 写 Penang。

| 代码 | 马来文 | 中文 |
| --- | --- | --- |
| `MY-01` | Johor | 柔佛 |
| `MY-02` | Kedah | 吉打 |
| `MY-03` | Kelantan | 吉兰丹 |
| `MY-04` | Melaka | 马六甲 |
| `MY-05` | Negeri Sembilan | 森美兰 |
| `MY-06` | Pahang | 彭亨 |
| `MY-07` | Pulau Pinang | 槟城 |
| `MY-08` | Perak | 霹雳 |
| `MY-09` | Perlis | 玻璃市 |
| `MY-10` | Selangor | 雪兰莪 |
| `MY-11` | Terengganu | 登嘉楼 |
| `MY-12` | Sabah | 沙巴 |
| `MY-13` | Sarawak | 砂拉越 |
| `MY-14` | Kuala Lumpur | 吉隆坡 |
| `MY-15` | Labuan | 纳闽 |
| `MY-16` | Putrajaya | 布城 |

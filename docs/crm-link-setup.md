# 把渠道关联 CRM：配置步骤、验收与退回

> 给运营者用：照着它把 Demo 实例的演示号从「CRM 收件箱」改成「在工作台回复并关联 CRM」，走真机验收；不行就照第八部分退回原样。依据 [DESIGN_CRM_LINK.md](product/DESIGN_CRM_LINK.md) 0.3 第 5、9、12、15 节（第 11 节 L-T10 的配置步骤）；命令、参数与拒绝的原因以 `backend/app/tenancy/cli.py`、`backend/app/workbench/crm_link.py`、`backend/app/workbench/accounts.py` 现在的代码为准。
>
> 文中尖括号里的都是占位，换成实际的值；真实的主机名、网址、编号、账号名与密钥不要写进本仓库（仓库是公开的）。每一步标明在哪一边做：**[Chatbot]** 或 **[CRM]**。

## 命令怎么跑

- 运营命令都在 Chatbot 的后端容器里跑（容器名用 `docker ps` 查），写法：

  ```
  docker exec -it <后端容器> python -m app.tenancy.cli <组> <命令> <参数…>
  ```

  要输密码的命令（例如 `workbench-account create`、`workbench-account reset-password`）必须带 `-it`，在终端里输入；本文用到的命令都不问密码，统一带上 `-it` 也无妨。会改东西的命令都要 `--actor <你的名字>`；本文用到的除了第八部分的 `channel set-handover` 之外还都要 `--reason <原因>`，`channel set-handover` 没有这个参数。
- 改了 Chatbot 的 `backend/.env` 之后，在 Demo 的部署目录 `<Demo 部署目录>` 里重建后端容器：

  ```
  docker compose -f docker-compose.prod.yml up -d --force-recreate backend
  ```

  `-f docker-compose.prod.yml` 不能漏：那个目录里还有一份本地开发用的 `docker-compose.yml`，不带 `-f` 时 compose 默认读它；曾经因此删掉了线上的后端容器、新的又起不来，网站 502 到手工恢复（见 `docker-compose.prod.yml` 开头）。只重启（`restart`）读不到 `.env` 里的新值，必须重建。
- CRM 那边改了环境配置同样要**重建**它的后端容器，怎么重建看 CRM 自己的部署文档 `DEPLOY.md`。

## 一、开始之前核对

- [ ] **[Chatbot] 只能在 Demo 实例上做。** `backend/.env` 里 `CHATBOT_ENV=demo`。做成的样子：不是 Demo 时第五部分的 `crm-link enable` 会拒绝（`not_demo`），什么都不改。
- [ ] **[Chatbot] 工作台已打开。** `backend/.env` 里 `WORKBENCH_ENABLED=true`，打开 `<工作台地址>/workbench/` 能看到工作台的页面。
- [ ] **[Chatbot] 记下演示号现在的样子。** `python -m app.tenancy.cli tenant list` 查租户代号，再 `python -m app.tenancy.cli tenant show --slug <租户代号>`，记下演示号那一行的 `phone_number_id`、`handover=…` 原文（是渠道自己的 `crm_inbox`，还是 `the tenant's default (crm_inbox)`）与 `crm_linked=false`。退回时要对照。
- [ ] **[Chatbot] 这个渠道没有开自动分配。** `tenant show` 不显示这一项，也没有只读的命令能直接查。`crm-link enable` 遇到开着的会拒绝（`assigning`）、什么都不改；那时先关掉再重跑：

  ```
  python -m app.tenancy.cli assignment disable --actor <你的名字> --phone-number-id <演示号的 phone_number_id> --reason <原因>
  ```

  做成的样子：输出 `switched assignment off: …`，或 `nothing changed: … does not assign its conversations already`。
- [ ] **[Chatbot] 没有别的租户的渠道关联着。** 对 `tenant list` 列出的每个别的租户跑 `tenant show --slug <租户代号>`，每个渠道都是 `crm_linked=false`。有的话 `crm-link enable` 会拒绝（`other_tenant_linked`）。
- [ ] **[Chatbot] CRM 的事件推送开着。** `backend/.env` 里 `CRM_EVENTS_ENABLED=true`，`CRM_EVENTS_URL`、`CRM_EVENTS_SECRET` 已填。做成的样子：用手机给演示号发一条，CRM 收件箱里出现这条。

## 二、登录密钥

1. **[本机]** 生成一把新的：`openssl rand -hex 32`。不写进任何会提交的文件。
2. 核对它与下面这几把都不相同：Chatbot 的 `CRM_EVENTS_SECRET`、`CRM_SEND_SECRET`，CRM 的 `CHATBOT_EVENTS_SECRET`、`CHATBOT_SEND_SECRET`、`SECRET_KEY`。
3. **[Chatbot]** 写进 `backend/.env` 的 `CRM_LOGIN_SECRET=`，`CRM_LOGIN_SECRET_PREVIOUS=` 留空；照上面的命令重建后端容器。做成的样子：`docker exec <后端容器> sh -c 'test -n "$CRM_LOGIN_SECRET" && echo set'` 打出 `set`（不打出密钥本身）。
4. **[CRM]** 同一个值写进 CRM 的 `CHATBOT_LOGIN_SECRET`，照 CRM 的 `DEPLOY.md` 重建它的后端容器。
5. 两边是否对得上，要到第七部分第 2 条点「去回复」才看得出：进得去就对了。

**轮换时：** 先在 Chatbot 把新值写进 `CRM_LOGIN_SECRET`、旧值移到 `CRM_LOGIN_SECRET_PREVIOUS`，重建（两把都设着时哪把签的都收）；再把 CRM 的 `CHATBOT_LOGIN_SECRET` 换成新值并重建；过了一分钟（旧令牌都过期了）把 `CRM_LOGIN_SECRET_PREVIOUS` 清空，再重建一次。只设 `CRM_LOGIN_SECRET_PREVIOUS`、`CRM_LOGIN_SECRET` 为空时，任何 CRM 令牌都不收。

## 三、账号

1. **[CRM] 查用户编号。** CRM 的页面上看不到用户编号：用能打开用户管理的账号登录 CRM，打开用户管理，在浏览器开发者工具的「网络」里找用户列表那次请求，看它的应答，每个人的 `id` 就是此人的用户编号。
2. **[Chatbot] 给要用的 CRM 用户逐个开通**，至少一位启用的主管（`--role supervisor`），而且不是 Acuven 人员的账号（`create-crm` 开出的都不是）：

   ```
   python -m app.tenancy.cli workbench-account create-crm --actor <你的名字> --tenant <租户代号> --reason <原因> --username <工作台用户名> --role <agent 或 supervisor> --crm-user-ref <CRM 用户编号>
   ```

   做成的样子：输出 `created, bound to the CRM user '<CRM 用户编号>', without a password: workbench account '<工作台用户名>' (id …)`。

- 命令不去 CRM 核对编号，填错也开得成，要到点「去回复」时才进不去；所以开之前把编号与 CRM 里的姓名再对一遍。
- 编号绑定后不改。一个 CRM 用户在一个租户里只绑一个账号，停用的也算（`crm_user_taken`）；这个人回来就用 `workbench-account enable` 重新启用原账号。
- CRM 的演示数据整个重灌之后，用户编号会全变：绑定的账号要用**新的用户名**重新开（停用的账号也占着用户名，`username_taken`）。先开好新的主管，再用 `workbench-account disable` 停用旧的账号；关联着的租户的最后一位主管停不掉。
- 角色在这里定，不跟 CRM 同步；CRM 停用这个人不会停用这里的账号，要在这里另外 `workbench-account disable`。

## 四、模板

- 顾客最后一条消息超过 24 小时，窗口就关了，只能发模板。工作台用的是用 `channel-template` 登记的、用途为 `agent_reply` 的模板，**不是**环境配置里的 `CRM_TEMPLATES`（那是 CRM 收件箱用的）。没登记，工作台在窗口关着时就什么都发不了。
- **[Chatbot]** 模板先在 Meta 审批通过；把 Meta 批准的正文原样存成 UTF-8 文本文件，`docker cp <正文文件> <后端容器>:<容器内路径>` 放进容器，再登记：

  ```
  python -m app.tenancy.cli channel-template add --actor <你的名字> --phone-number-id <演示号的 phone_number_id> --reason <原因> --name <模板名> --language <语言> --purpose agent_reply --body-file <容器内路径>
  ```

  做成的样子：输出 `registered template '<模板名>' in <语言> of channel … agent_reply, … parameters`；`tenant changes --slug <租户代号>` 里能看到这条登记。

## 五、切换

1. **[Chatbot]** 一条命令同时把渠道自己的接手方式改成工作台并打开关联：

   ```
   python -m app.tenancy.cli crm-link enable --actor <你的名字> --phone-number-id <演示号的 phone_number_id> --reason <原因>
   ```

   做成的样子：输出 `linked to the CRM: channel … its handover … -> workbench; recorded in config_change`。被拒时什么都不改，原因与下一步写在输出里：`not_demo`（不是 Demo）、`not_whatsapp`（不是 WhatsApp 渠道）、`assigning`（开着分配，见第一部分）、`other_tenant_linked`（别的租户的渠道关联着）、`no_supervisor`（没有启用的、不是 Acuven 人员的主管，见第三部分）。
2. **[Chatbot]** `tenant show --slug <租户代号>`：演示号那一行是 `handover=workbench` 与 `crm_linked=true`。
3. **[CRM]** 填 `WORKBENCH_URL`（工作台的地址，只到域名与端口，例如 `https://<工作台域名>:<端口>`，不带路径）与 `WORKBENCH_TENANT`（租户代号，用 `tenant list` 查），照 `DEPLOY.md` **重建** CRM 的后端容器。命令的输出与设计第 9 节写的是「重启」，这里一律要重建：只重启读不到新值。
4. **[CRM]** 做成的样子：收件箱与联系人页上出现「去回复」。`WORKBENCH_URL`、`WORKBENCH_TENANT`、`CHATBOT_LOGIN_SECRET` 缺一个，「去回复」就不出现。

## 六、切换之后的样子

- 切换时这个渠道上已有对话的 CRM 负责人被清空：在 CRM 下一次带回负责人之前，这些对话只有主管看得到。
- 已有的对话要等顾客再来一条消息才能打字回复，其间只能发模板（第四部分）。
- CRM 收件箱残留的回复框与「交还」都不起作用：Chatbot 一律拒绝。

## 七、真机验收

要备齐的人与东西：

- 甲、乙：两位绑定了工作台账号的同事（`--role agent`）；
- 一位绑定了的主管；
- 一位**没有**绑定的 CRM 用户：用 CRM 管理员。此人要看得到这位联系人，看不到的会先被 CRM 拦下，测不到工作台的拒绝；
- 一部没在演示号上说过话的手机。

第 7、8 条要拿到「去回复」的链接：工作台页面一打开就把令牌从地址栏抹掉，所以在 CRM 页面的开发者工具「网络」里看点「去回复」那次请求的应答，里面有整条链接。链接 60 秒内有效、只能用一次。

- [ ] 1. 新访客在演示号上发消息：CRM 建联系人并分给销售甲；Chatbot 的对话行记下甲。
  怎么做：用那部手机发一条；在 CRM 里看新联系人分给了谁：CRM 分给的那位就当甲，另一位绑定了的同事当乙。Chatbot 这边没有命令能查，第 2 条甲进得去、列表里有这段，第 4 条乙看不到，就说明记下的是甲。
- [ ] 2. 访客要人工：CRM 提醒甲；甲点「去回复」，新标签页直接进到这段对话，没有要求输入密码。
  怎么做：在手机上要求转人工；甲在 CRM 的提醒处点「去回复」。
- [ ] 3. 甲回复：访客在手机上收到；CRM 的只读记录里出现这条，标明是甲。
- [ ] 4. 销售乙在工作台里看不到这段；主管看得到。
  怎么做：乙、主管各自从 CRM 点「去回复」进工作台看列表。
- [ ] 5. CRM 把负责人改成乙：甲的页面上这段消失，乙的出现（最多晚一次 `/changes` 轮询）。
  怎么做：在 CRM 编辑联系人的负责人；甲、乙的工作台页面都开着，等几秒。
- [ ] 6. 乙交还：AI 恢复回答；CRM 显示状态变了。
  怎么做：乙在工作台点交还，手机再发一条，看 AI 回答。
- [ ] 7. 同一张令牌第二次用、过期的令牌、没绑定账号的 CRM 用户：都进不去。
  怎么做（用没登录工作台的无痕窗口）：一条链接用过之后再打开一次；另一条等过了 60 秒再打开；用管理员点「去回复」。三种都看到「链接一分钟内有效、只能用一次，请回 CRM 重新点」一类的提示，进不去。
- [ ] 8. 主管已登录时点甲发来的「去回复」链接：先看到确认，不确认就仍是主管。
  怎么做：甲点「去回复」，从开发者工具拿到链接，60 秒内发给主管；主管在已登录工作台的浏览器里打开，看到确认，不点继续，页头仍是主管的用户名。
- [ ] 9. CRM 收件箱残留的回复框发不出，CRM 显示明确失败（不是「结果不明」）；残留的「交还」也不起作用。
  怎么做：在 CRM 收件箱里对这段对话用回复框发一条、点一次交还；手机上收不到，工作台里的状态不变。

## 八、退回

验收不过，两边都要做，才算回到原样：

1. **[Chatbot]** 一条命令关掉关联、把渠道自己的接手方式改回 CRM 收件箱：

   ```
   python -m app.tenancy.cli crm-link disable --actor <你的名字> --phone-number-id <演示号的 phone_number_id> --reason <原因> --handover crm_inbox
   ```

   做成的样子：输出 `unlinked from the CRM: channel … its handover workbench -> crm_inbox`；`tenant show` 里是 `handover=crm_inbox` 与 `crm_linked=false`。推送照旧，不用改。第一部分记下的原样若是 `the tenant's default (crm_inbox)`，再跑 `python -m app.tenancy.cli channel set-handover --actor <你的名字> --phone-number-id <演示号的 phone_number_id> --tenant-default` 改回跟随租户默认值。
2. **[CRM]** 清空 `WORKBENCH_URL`，照 `DEPLOY.md` **重建**后端容器。只重启的话「去回复」还在，点进去被工作台拒绝。做成的样子：「去回复」不见了，CRM 收件箱的回复框又能发出。

CRM 收件箱改成只读（设计第 9 节第 5 步，CRM 第 8 节第 4 项）上线之后，就不能这样退回了。

# 工作台与自动分配：配置步骤

> 给运营者用：照着它给一个租户打开工作台、开账号，让渠道的人工回复走工作台，需要时再打开自动分配。依据 [DESIGN_WORKBENCH.md](product/DESIGN_WORKBENCH.md) 0.5 第 4.3、4.4、5.12、9、10 节（第 14 节 W-21 的配置步骤）；命令、参数与拒绝的原因以 `backend/app/tenancy/cli.py`、`backend/app/workbench/accounts.py`、`switch.py`、`templates.py` 与 `backend/app/tenancy/service.py` 现在的代码为准，设置页能改什么以 `backend/app/routers/workbench_manage.py` 开头的说明为准。
>
> 文中尖括号里的都是占位，换成实际的值；真实的主机名、网址、IP、服务器路径、手机号、渠道编号、账号名与密钥不要写进本仓库（仓库是公开的）。按第一到第五部分的先后做；第六部分只对共存号，第七部分只对要关联 CRM 的渠道。

## 命令怎么跑

- 运营命令都在后端容器里跑（容器名用 `docker ps` 查），写法：

  ```
  docker exec -it <后端容器> python -m app.tenancy.cli <组> <命令> <参数…>
  ```

  要输临时密码的命令（`workbench-account create`、`workbench-account reset-password`）必须带 `-it`、在终端里输：标准输入不是终端时命令直接拒绝，不能用管道或环境变量传。下文只写 `python -m app.tenancy.cli` 之后的部分。
- 会改东西的命令都要 `--actor <你的名字>`。`workbench-account`、`assignment`、`channel-template` 三组的命令还都要 `--reason <原因>`；`channel set-handover`、`tenant set-default-handover` 没有这个参数。
- 每条改动都记进 `config_change`，`tenant changes --slug <租户代号>` 能看到；没改动的输出 `nothing changed: …`，什么都不记。被拒时什么都不写，输出里写着原因和下一步。

## 一、打开工作台

1. **核对来源地址。** 登录的锁定按后端看到的来源地址算：60 分钟内同一来源、同一公司代号与用户名失败满 10 次，或同一来源失败满 30 次，就锁定。后端看到的必须是访客自己的地址；如果看到的全是前端容器的地址，一个人输错 30 次就会把所有同事锁住（设计 4.4）。
   - Demo 实例：前端到后端的转发已经做好并实测过，不用再做。
   - 生产实例：这条转发还没有做。做好并实测之前不要在生产实例上打开工作台。实测的方法是在两个不同的网络（例如办公室网络和手机流量）各输错一次，登录记录表 `workbench_login_attempt` 里这两条的 `source_key` 不同。
2. **改配置。** 在 `backend/.env` 里写 `WORKBENCH_ENABLED=true`（这一项默认关），然后在部署目录 `<部署目录>` 里重建后端容器：

   ```
   docker compose -f docker-compose.prod.yml up -d --force-recreate backend
   ```

   `-f docker-compose.prod.yml` 不能漏（照 `backend/.env.example` 里的写法）；只 `restart` 读不到 `.env` 里的新值，必须重建。
3. 做成的样子：打开 `<工作台地址>/workbench/`，能看到登录页，上面有公司代号、用户名、密码三项。

## 二、账号

先开至少一位主管，第五部分打开自动分配时要用到。

1. **开账号**，一人一条：

   ```
   workbench-account create --actor <你的名字> --tenant <租户代号> --reason <原因> --username <用户名> --role <agent 或 supervisor>
   ```

   命令会让你在终端里输两次临时密码，屏幕上不显示。两次必须一样，长度 12～128 个字符，不能和用户名相同。用户名会转成小写，长度 3～32 位，只能用小写字母、数字、`.`、`_`、`-`，第一位必须是字母或数字。
   做成的样子：输出 `created: workbench account '<用户名>' (id …); 0 sessions revoked, … supervisor notices; recorded in config_change`。
2. **Acuven 人员的账号**必须有到期日，要加上 `--platform-staff --expires-in-days <1～30>`；别人的账号不能带 `--expires-in-days`。到期后账号自动停用。要恢复，先改到期日，再重新启用：

   ```
   workbench-account set-expiry --actor <你的名字> --tenant <租户代号> --reason <原因> --username <用户名> --expires-in-days <1～30>
   workbench-account enable --actor <你的名字> --tenant <租户代号> --reason <原因> --username <用户名>
   ```

   做成的样子：分别输出 `expiry … days from now: …` 和 `enabled: …`。`set-expiry` 对不是 Acuven 人员的账号会拒绝；已到期的账号不先改到期日，`enable` 会拒绝。
3. **告诉同事**三样东西：公司代号（就是租户代号）、用户名、临时密码。临时密码 72 小时内有效，过期后登录会被当作密码错误。第一次登录必须先改密码，改完才能用工作台。
   做成的样子：同事登录后先看到「先设置新密码」，改完进到对话列表。
4. **其余的账号命令**，参数都是 `--actor <你的名字> --tenant <租户代号> --reason <原因> --username <用户名>`，再加各自的参数：

   | 命令 | 做什么 | 做成的样子（输出开头） |
   | --- | --- | --- |
   | `workbench-account reset-password` | 设一个新的临时密码（在终端里输两次，72 小时内有效），并撤销这个账号的全部会话 | `temporary password set: …` |
   | `workbench-account disable` | 停用账号，撤销全部会话，收回他名下的对话；落进空队列的对话会提醒主管 | `disabled: …` |
   | `workbench-account enable` | 重新启用，状态是离开 | `enabled: …` |
   | `workbench-account set-role --role <agent 或 supervisor>` | 改成同事或主管；改成同事时会一并清掉提醒号码 | `role …: …` |
   | `workbench-account set-notify-number --number <号码，国家码开头>`，或 `--clear` | 登记或清空主管的提醒号码，见第四部分 | `notify number set: …` 或 `notify number cleared: …` |
   | `workbench-account create-crm` | 开一个绑定 CRM 用户、没有密码的账号，只用于关联 CRM 的渠道 | 见 [crm-link-setup.md](crm-link-setup.md) 第三部分 |

   每条账号命令真的改了东西，租户里每位启用的主管（没到期的）都会收到一条页面内提醒；改到期日、改提醒号码也一样。
5. **最后一位主管。** 只要租户里有渠道开着自动分配，或者关联了 CRM，最后一位启用的主管就不能停用（`disable`），也不能改成同事（`set-role --role agent`）。Acuven 人员的主管不算在内。被拒时输出 `… is the last enabled supervisor …`。要么先把另一个账号改成主管，要么先关掉自动分配和关联。
6. **锁定**到时间会自己解除，没有人工解锁的办法；已经登录的人不受影响。同一间办公室共用一个出口地址时，有人连续输错就可能把整间办公室锁一小时，事先告诉同事。

## 三、把渠道的接手方式改成工作台

1. 先看渠道现在的接手方式：`tenant show --slug <租户代号>`，找到这个渠道那一行的 `phone_number_id` 和 `handover=…`。
2. 只改这一个渠道：

   ```
   channel set-handover --actor <你的名字> --phone-number-id <phone_number_id> --handover workbench
   ```

   或者把租户的默认接手方式改成工作台，所有跟着默认值的渠道一起改：

   ```
   tenant set-default-handover --actor <你的名字> --slug <租户代号> --default-handover workbench
   ```

   做成的样子：输出 `changed channel '<phone_number_id>': handover workbench (id …)`（或者 `changed tenant '<租户代号>': default handover workbench (id …)`）；`tenant show` 里那一行是 `handover=workbench` 或 `handover=the tenant's default (workbench)`。
3. 会被拒绝的情况：
   - 不是 WhatsApp 的渠道不能改成工作台。改租户默认值时，只要有一个跟着默认值的渠道不是 WhatsApp，整条都会被拒，输出里会点出是哪个渠道。
   - 以后要改回别的接手方式时：渠道开着自动分配会被拒，先 `assignment disable`；渠道关联着 CRM 会被拒，先关掉关联。
4. 切换以后，渠道上已有的对话要等顾客再发来一条消息，才能在工作台里打字回复；在那之前只能发模板（第四部分的 `agent_reply`）。这是正常的，不是故障。

## 四、模板

每个模板都要先由 Acuven 人员在租户的 WABA 里提交、在 Meta 审核通过，再登记到这里。命令不会去 Meta 核对。

| 用途 | 是什么 | 参数 |
| --- | --- | --- |
| `agent_reply` | 顾客最后一条消息超过 24 小时、窗口关了之后，同事唯一能发的消息 | 0～10 个 |
| `queue_reminder` | 某个组的队列从空变成有对话时，用 WhatsApp 提醒主管 | 正好 1 个，就是组名 |
| `timeout_reminder` | 有对话超时没人回、被系统收回时，用 WhatsApp 提醒主管 | 正好 1 个，就是组名 |

1. 把 Meta 批准的正文原样存成 UTF-8 文本文件。参数写成 `{{1}}`、`{{2}}`……，从 1 开始，中间不能跳号；正文最长 1024 个字符。用 `docker cp <正文文件> <后端容器>:<容器内路径>` 放进容器，然后登记：

   ```
   channel-template add --actor <你的名字> --phone-number-id <phone_number_id> --reason <原因> --name <模板名> --language <语言> --purpose <用途> --body-file <容器内路径>
   ```

   做成的样子：输出 `registered template '<模板名>' in <语言> of channel '<phone_number_id>' (id …), <用途>, <n> parameters; recorded in config_change`。
2. 两种提醒用途，每个渠道各自只能有一个启用中的模板。要换成新的，先停用旧的：

   ```
   channel-template disable --actor <你的名字> --phone-number-id <phone_number_id> --reason <原因> --name <模板名> --language <语言>
   ```

   做成的样子：输出 `disabled template …`。停用的模板记录会保留，用同样的正文再 `add` 一次就重新启用。同一个名称和语言不能换正文：要改正文，就在 Meta 用新名字提交一个新模板。
3. 两种提醒建议的正文（设计第 10 节）：
   - 排队：`「{{1}}」有新的对话在排队，请到工作台查看。请勿回复此消息。`
   - 超时：`「{{1}}」有对话超时未回复，已被系统收回，请到工作台查看。请勿回复此消息。`
4. **主管的提醒号码**：先征得这位主管本人同意，再登记，并把同意的情况写进原因：

   ```
   workbench-account set-notify-number --actor <你的名字> --tenant <租户代号> --reason "<主管> 本人于 <日期> 同意接收提醒" --username <主管的用户名> --number <号码，国家码开头>
   ```

   只有主管能登记提醒号码。WhatsApp 提醒从对话所在渠道的号码发出，同一位主管 5 分钟内最多收到一条。渠道没有登记对应用途的模板，或者主管没有登记号码，就只有工作台页面内的提醒。

## 五、自动分配

1. **打开之前要齐备**：渠道的接手方式是工作台（第三部分）；租户里至少有一位启用的、不是 Acuven 人员的主管（第二部分）；渠道没有关联 CRM（第七部分）。提醒模板（第四部分）可以以后再补，没有的话主管只收到页面内提醒。
2. **打开：**

   ```
   assignment enable --actor <你的名字> --phone-number-id <phone_number_id> --reason <原因>
   ```

   做成的样子：输出 `switched assignment on: channel '<phone_number_id>' (id …); recorded in config_change`；同事登录后，对话列表最上面会出现上线状态这一行。被拒时：`not_workbench`（接手方式不是工作台，见第三部分）、`no_supervisor`（没有合适的主管，见第二部分）、`crm_linked`（关联着 CRM，见第七部分）。
3. **默认组里没有人。** 租户还没有默认组的话，命令会自动建一个，名字叫「默认组」，输出里会多一行 `created the tenant's default group '默认组' …, with no one in it`。由主管登录工作台，在设置页的「组」里把同事加进去。
4. **同事要上线。** 新开的账号都处于离开状态。同事登录后要自己点「上线」，才会被分到对话。
   没有人在组里，或者组里的人都没上线，这两样缺一样，对话都只会排队。做成的样子：组里有一位同事在线时，顾客要找真人，这段对话会分到他手上。
5. **组、类别与规则都在设置页里改**，只有主管能改：「分配」里是分法、默认组、选单等待时间、空闲多久转为离开、多久没回复就收回、每人最多自动分到几段对话；「组」里可以新建、改名、删除组，以及设定组员；「类别」里可以新建、修改、删除顾客选单上的类别和它们对应的组。
6. **关掉：**

   ```
   assignment disable --actor <你的名字> --phone-number-id <phone_number_id> --reason <原因>
   ```

   做成的样子：输出 `switched assignment off: channel … ; … conversations handled: … left with the colleagues, no longer assigned, and … whose round was ended; recorded in config_change`。在同事手上的对话留在原来的人手上，但不再参与分配；这些对话从关掉的那一刻起 24 小时内没人动，就交回 AI。还在排队或等着定组的那一轮会直接结束。关掉之后才能把接手方式改成别的。

## 六、共存号

渠道是共存号（`tenant show` 里 `coexistence=true`，号码同时在 WhatsApp Business App 上用）时，`assignment enable` 的输出里会附上一段提示。要和同事约定：只在工作台里回复，不要在手机上回。在手机上回了，这一轮机器人不再回答，这段对话也不再自动分配，回复超时也不会被收回。

## 七、关联 CRM 的渠道

关联了 CRM 的渠道，对话由 CRM 分配，所以不能开自动分配：`assignment enable` 会拒绝（`crm_linked`）；反过来，开着自动分配的渠道也不能关联 CRM。关联的步骤和 `workbench-account create-crm` 的用法见 [crm-link-setup.md](crm-link-setup.md)，这里不重复。

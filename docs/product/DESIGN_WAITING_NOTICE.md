# 顾客要找真人时，用 WhatsApp 通知同事

> 2026-12-26 · Kelvin 同日批准（方式用 WhatsApp，按本设计写）。只用在同事用手机 App 回复的渠道；用工作台的渠道已经有自己的提醒（[DESIGN_WORKBENCH.md](DESIGN_WORKBENCH.md) 第 10 节），不变。

## 1. 做出来是什么样

顾客说要找真人，AI 照旧回「已转给同事」并停下来。大约半分钟内，指定的同事手机收到客服号发来的一条 WhatsApp（Utility 模板，两个参数：号码末四位、等待人数）：

```text
Customer waiting for a reply. A customer asked to speak to a person. Phone number ending in {{1}}. Customers waiting now: {{2}}. Please reply to them in the WhatsApp Business app. This is an automatic message, so please don't reply here.
```

同事在客服号的手机 App 里回复顾客后，就算有人处理了。

## 2. 规则

| 情况 | 怎么做 |
| --- | --- |
| 什么时候发 | 顾客被转给真人时，一轮里先提醒一次 |
| 没人处理 | 这一轮开始 30 分钟后再提醒一次，之后不再发 |
| 同事已经回复，或对话已交还 AI、已过期 | 不再提醒 |
| 几位顾客同时要找真人 | 一个渠道 5 分钟内最多一条，写到期的那几位里最新一位的末四位，和一共几位在等 |
| 晚上 | 照样发 |
| 发送失败 | 顾客那边不受影响，记一条错误，不补发；第一次失败的话，30 分钟那次就是补发 |
| 进程重启 | 状态在数据库里，重启后接着发，不重复。刚好在写下时刻之后、发出之前重启，会漏掉那一条 |

- 提醒里只有顾客号码的末四位，没有名字、完整号码和聊天内容。用了用户名、不给号码的顾客写 `(hidden)`。
- 与工作台 D-16 的不同：主管的提醒只写组名，因为可以进工作台看；这里只能在手机 App 里找顾客，所以写末四位。

## 3. 收提醒的号码

渠道的 `admin_numbers`，每个号码各一条。所以：

- 不能是客服号自己。
- 不能是当顾客用的号码：它发给客服号的话会被当成同事的，AI 不回答。
- 它同时可以发 `#list`、`#hold`、`#bot`。

## 4. 做法

- **数据库**（迁移 0013）：
  - `customer_conversation.person_noticed_at`，`DATETIME(3)` 可空：这段对话最近一次轮到提醒的时刻。一轮结束不清，早于这一轮 `since` 的就是上一轮的。
  - `channel_template.purpose` 加 `person_waiting`，也是一种提醒：每个渠道只能有一条启用的，正好两个参数。
- **哪些对话**：渠道启用、有效的接手方式是 `phone_app`、没有开分配；对话是 `requested`，`since` 已到、没有过期。
  - 第一次：`person_noticed_at` 为空，或早于 `since`。
  - 第二次：`person_noticed_at` 早于 `since` 加 30 分钟，而现在已经到了那一刻。
- **限流**：渠道上最大的 `person_noticed_at` 不到 5 分钟，就什么都不写，留到后面的轮次；到时一条带上全部在等的人数。
- **由谁发**：后台循环（`services/handover.py`，5 秒一轮）加一步。先锁渠道那一行，写下时刻、提交，再发送；两个进程同时跑也只发一次。发送时不占着事务。
- **没有登记号码或模板**：照样写下时刻，每次提醒记一条错误，不会每 5 秒记一条。
- **不留痕**：提醒不写进对话记录、不推给 CRM；日志只写渠道的编号，不写任何号码，末四位也不写。
- **启动核对**：手机 App 接手、回复范围是所有顾客、没开分配的渠道，没有登记号码或模板时，`app.switch_check` 报出来。
- **分两步交付**：先数据库与规则，再发送与启动核对。

## 5. 上线前要人做的

1. 定一个收提醒的手机号，登记进渠道的 `admin_numbers`。
2. 在 Meta 后台提交第 1 节的文字审批（类别 Utility），通过后用 `channel-template add --purpose person_waiting` 登记。
3. 客服号绑付款卡：Meta 对这种提醒按条收费。
4. 隐私说明里写明会把号码末四位发给处理对话的同事。

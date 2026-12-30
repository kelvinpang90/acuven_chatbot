# Production Instance: Data Flow and Personal Data Notice (PDPA)

> Applies to: Acuven's own WhatsApp AI customer service (the production instance, `CHATBOT_ENV=production`) · Updated: 2026-12-30 · [中文](data-flow-production.md) · For the Demo instance see [data-flow-pdpa.en.md](data-flow-pdpa.en.md)

## Where things stand

- The production instance was deployed on 2026-12-25. As of this update **no customer service number is connected**: there is no channel, the model key is empty and there is no public entry point, so it receives no customer messages. Once the number is connected, the channel's allowlist holds only test numbers at first and is then opened to everyone.
- WhatsApp only. The workbench, the CRM link, the website chat window, keeping media originals, and calling models through `ai_billing_hub` are all switched off; there is no admin console, no industry back office and no operator web chat; no ERP, CRM or other business system is connected.
- Colleagues reply in the WhatsApp Business App on their phones (a coexistence number, handover mode `phone_app`).
- This notice describes the system with those switches off. Before any of the items in the last section is switched on, this notice is updated first.

## In one sentence

Customers' data is stored on **servers in Malaysia hosted by Acuven**; the database is also backed up nightly to cloud storage (Cloudflare R2), which may be outside Malaysia. Conversations are sent to an AI provider only when AI processing is needed (writing a reply, speech to text), and under the providers' commercial terms that content is **not used to train their models by default**.

## Where a customer's message goes

```
Customer's WhatsApp ──► Meta (official WhatsApp API) ──► Our server ──► Anthropic (Claude: writes the reply)
                                                          │         └─► OpenAI (voice messages only: speech to text)
                                                          ├─► Colleagues' phone app: they see the conversation and reply there; replies are recorded here too
                                                          └─► Admin numbers: a WhatsApp reminder from the service number when a customer asks for a person
```

## What is stored, where, and for how long

"Retention period" is set per tenant, **12 months** by default; a cleanup that starts at 04:00 every day (Kuala Lumpur time) deletes what is past it, and the table says what each kind of record is counted from.

| Data | Where | Retention |
|---|---|---|
| Current conversation memory: phone number (for a customer who hides it, the WhatsApp user ID and username), name, language, last 20 exchanges, and the tool calls behind those replies (the input, and the first 2,000 characters of each result; may include names, phone numbers, addresses and orders) | Our server (Redis) | **Deleted automatically 7 days** after the last message |
| Full conversation log: every customer message (recorded on arrival, including those the AI does not answer), the AI's replies, and replies colleagues send from the phone app. For a location it keeps the place name, address and coordinates; for a contact card, the name and phone number on it (which may be someone else's) | Our server (MySQL) | Counted from each message's own time, **deleted automatically at the end of the retention period** |
| Input and output of every tool call (for example handing over to a person) | Our server (MySQL) | Counted from each call's own time, deleted at the end of the retention period |
| Usage and cost of every model call, with the customer's number or WhatsApp user ID, no conversation content | Our server (MySQL) | **Kept indefinitely**, even after the conversation is deleted |
| A coexistence number's sync data: the chat history in the phone app that Meta sends once when the number is connected, and later contact changes | Our server (files, one per day received) | Counted from **the day it was received**, deleted at the end of the retention period; the old chats sent on connecting count from that day too |
| Handover status of each conversation: the customer's number or WhatsApp user ID, whether the AI or a colleague is replying, since when, the end of a `#hold` | Our server (MySQL) | Counted from the row's last change, deleted daily once nobody is handling it and the retention period has passed. On a phone-app channel a customer's new message is not a change, so the row can be deleted on schedule while the conversation goes on (the conversation log is not affected) |
| Numbers in the channel settings: admin numbers (the same numbers that get the reminders) and allowlisted numbers | Our server (MySQL) | Cleared when removed from the settings |
| Configuration change records (who changed what and when; can include the numbers above) | Our server (MySQL) | Deleted at the end of the retention period |
| Server logs (contain phone numbers, and in some cases the customer's own words) | Our server | Rotated by size (about 30 MB at most), cleared on every system update |
| Photos, PDFs and voice messages sent by customers | **Not written to disk.** Photos are used for that reply only; PDFs are held in memory, only the latest one per customer and those of at most 5 customers across the server, the least recently used going first, and are gone when the server restarts; voice audio is discarded once transcribed | — |
| Database backups (everything in MySQL above) | Our server; a second copy in Cloudflare R2 | 7 days on our server; in R2 per the bucket's rule, **duration to be confirmed**. Content deleted on schedule or by hand stays in the backups until those backups expire |

## What third-party providers receive

| Provider | Purpose | What they receive | Provider's policy (from their official pages) |
|---|---|---|---|
| **Anthropic** (Claude) | Understand the question, write the reply | Conversation history, a summary of the customer record (phone number, name, etc.), the company's information, photos and PDFs the customer sent | API data is **not used for training by default**; inputs and outputs are **deleted within 30 days**; content flagged for usage policy violations is kept for up to 2 years |
| **OpenAI** (Whisper) | Speech to text | Audio of voice messages | API data is **not used for training by default**; the documentation lists **no abuse-monitoring retention** for the transcription endpoint |
| **Meta** (WhatsApp) | Sending and receiving messages; reminding the admin numbers when a customer asks for a person; admin numbers' commands and answers | All WhatsApp messages and media, colleagues' phone-app replies included; reminders to the admin numbers, which contain only the **last four digits** of the customer's number and how many are waiting - no name, full number or message content; the answer an admin number gets to `#list`: the last four digits of up to 10 customers on that channel from the past 24 hours (of the WhatsApp user ID for a customer who hides their number), and the first 20 characters of the last message in each conversation (which may be the customer's, the AI's or a colleague's) | Messages and media are kept by Meta for at most **30 days** |
| **Cloudflare** (R2) | Storing database backups | Database backup files | Kept per Acuven's bucket rule |

None of these providers' servers are part of our system, and they may be located outside Malaysia.

## Who can see the data

- **Colleagues replying in the phone app:** see every conversation on that number in the WhatsApp Business App, just as without the AI
- **Admin numbers** (the people who get the reminders): the last four digits and the number waiting, in each reminder; the last four digits and the start of the last message from `#list`; can pause the AI or hand back to it with `#hold` and `#bot`
- **Acuven's operations staff:** run operator commands in the container on the server, and so see the numbers in the channel settings
- **Server administrators:** have direct access to the database, logs, sync files and backups
- The production instance has **no** admin console, no industry back office, and no single key that opens every tenant
- The customer: sees their own conversation in WhatsApp

## Requests to access or delete

- **Not a feature; we handle them by hand.** A manual deletion covers, together: the conversation log, tool calls, usage records, handover status, the numbers in the settings and in configuration change records, sync files, the memory in Redis, and the originals once keeping them is switched on. It cannot be undone, and the content stays in backups until they expire.
- A customer who contacts Acuven directly and asks for deletion has it done **within 30 days**; a request from another business's customer is passed to that business first.
- After a business stops using the service, the chat history and contacts shared on connecting are kept until it asks for deletion, and deleted within 30 days of the request (section 8 of the website's privacy policy); this system applies the same rule to all of that tenant's conversation records. Stopping does not itself trigger deletion, and the retention period keeps running, so records past it are deleted earlier than the website says.
- Identity: **whoever is using that WhatsApp number is treated as that customer**, with no second check.

## Material a business uploads itself (self-service content, not switched on)

Once the workbench's "AI content" page is switched on, a supervisor at a subscribing business fills in or uploads the company's information, and the AI answers customers from it. The feature is still being built and is off on both instances (design, in Chinese: [DESIGN_SELF_SERVICE_CONTENT.md](product/DESIGN_SELF_SERVICE_CONTENT.md)). Once on:

**Only put in what customers may know.** After publishing, the AI may tell any of it to any customer. Leave out customer lists, costs, passwords and identity document numbers. Before including a staff member's name or phone number, let that person know.

| Data | Where | Retention |
|---|---|---|
| The uploaded files themselves (Excel, PDF, Word) | **Not stored** by this system; held in memory while being processed | Discarded once processed |
| What was read from an Excel file (including columns not used) or drawn out of a PDF or Word file by the AI, waiting for the supervisor to check | Our server (MySQL) | Deleted at once when added to the draft or discarded, otherwise after **7 days** |
| Upload records: file name, who uploaded it, whether it worked | Our server (MySQL) | **Deleted automatically after 30 days**; an item added to the draft keeps the file and page it came from, for as long as the draft and versions hold it |
| The draft and the last 20 published versions, with who edited and who published | Our server (MySQL) | Kept while the business uses the service; versions older than the last 20 are deleted at the next publish (never the one in use) |
| Conflicts the AI found, with the sentences concerned | Our server (MySQL) | Replaced when the next check finishes; deleted with the items they concern |
| Licence type and number for selling alcohol or over-the-counter medicine, and who switched it on and when | Our server (MySQL) | The latest is kept with the content; earlier ones stay only in the configuration change records, deleted automatically at the end of the retention period |
| A supervisor's test chats | Our server (Redis) | **Deleted automatically 2 hours** after the last message |

**What Anthropic receives** (passing through `ai_billing_hub` first where calling models through it is switched on, handled as the table in the next section says; sent directly where it is not):

- The contents of uploaded PDF and Word files, to turn them into items. Excel files are read by our own program and are not sent.
- **The whole draft after every save**, and the items waiting to be checked, to look for conflicts. This **does not wait for publishing**, and includes what came from Excel or was typed in.
- What the supervisor says in a test chat, with the draft at that moment.
- After publishing, the company's information, sent along with the conversation each time a customer asks something.
- Not sent: which file an item came from, who entered it, licence numbers.

**Who can see it:** the business's supervisors; Acuven's operations staff and server administrators. Other colleagues at the business cannot see this page. On the page, a test chat is visible only to the supervisor having it. Customers cannot see the material itself, but the AI tells them what has been published.

**Changing and deleting:**

- After a supervisor changes or deletes an item, the AI stops saying it only once they **publish again**. The old text remains in earlier versions (up to 20), in conversations the AI has already answered, and in backups that have not expired; in a conversation still going on, the AI can see what it said earlier and may repeat it.
- Removing something from the earlier versions too (personal data put in by mistake, for example) cannot be done on the page; contact Acuven and we delete it by hand.
- After a business stops using the service, its material follows the same rule as its conversation records: kept until it asks for deletion, then deleted by hand within 30 days of the request.

## What changes once switched on (this notice is updated first)

| Switch | What it adds |
|---|---|
| Website chat window | Anonymous conversations from the website: the full text is **kept indefinitely, not deleted by the retention period**; the recent conversation memory in Redis lasts only 24 hours; the visitor ID is a hash of a random credential kept in the browser; the visitor's IP is kept only as a hash in rate-limit counters, for at most 24 hours, and an IPv4 hash can be reversed by trying every address, so it is not anonymous; the shared nginx's access logs still hold the IP; usage records are kept indefinitely as above. Anthropic receives the recent conversation and the company's information, without IP or visitor ID. Visitors are anonymous: to access or delete their data, they tell us over WhatsApp or email roughly when and what, and we find it by hand |
| Keeping originals | Kept only on channels whose handover mode is the workbench; on a phone-app channel switching it on keeps nothing. Photos, voice, video, stickers and files are saved as files on the server and follow the conversation retention period, deleted with it; originals **are not backed up** |
| Calling models through `ai_billing_hub` | The conversations, photos and files sent to Anthropic pass through it first: it does not store them in a database or log them, but large requests are briefly written to disk and deleted when the request ends, and conversation IDs are kept long-term with the usage. After the switch nothing goes to OpenAI directly: until speech to text is offered through it, customers' voice messages cannot be understood |
| Workbench | Colleague accounts, sign-in records, assignment records, in-page notices and drafts, on the same rules as the matching rows of [data-flow-pdpa.en.md](data-flow-pdpa.en.md) |
| Members and business systems in the website window | Accepted on the Demo first; connecting a real business system needs its own approval. Once on: the member ID the website gives is kept in the conversation record in Redis and deleted with it, 24 hours after the last message; what the business system returns for a message (which may include orders, names and addresses) is sent to Anthropic to write the answer, without the member ID or sign-in token; the raw response is not stored separately - a lookup records only the capability name, input, outcome and size - but whatever the AI writes in its answer stays in the website conversation, which is kept indefinitely; every action taken for a customer (with the member ID, what was done and the outcome) is deleted at the end of the retention period, like tool calls |
| Self-service content | See the section above, "Material a business uploads itself" |
| CRM link | Not before phase 3; a separate design comes first |

## Sources for provider policies

- Anthropic data retention: https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data
- Anthropic model training: https://privacy.claude.com/en/articles/7996868-is-my-data-used-for-model-training
- OpenAI API data controls: https://developers.openai.com/api/docs/guides/your-data
- Meta WhatsApp Cloud API data privacy: https://developers.facebook.com/docs/whatsapp/cloud-api/overview/data-privacy-and-security/

*This notice describes how data moves through the system technically. It is not legal advice.*

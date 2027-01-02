# AI Customer Service: Data Flow and Personal Data Notice (PDPA)

> Applies to: Acuven WhatsApp AI customer service demo (chatbot.acuventech.com) · Updated: 2026-12-30 · [中文](data-flow-pdpa.md) · For the production instance see [data-flow-production.en.md](data-flow-production.en.md)

## In one sentence

Your customers' data is stored on **servers in Malaysia hosted by Acuven** (the ERP and CRM run there too); the database is also backed up nightly to cloud storage (Cloudflare R2), which may be outside Malaysia. Conversations are sent to an AI provider only when AI processing is needed (for example, to write a reply), and under the providers' commercial terms that content is **not used to train their models by default**.

## Where a customer's message goes

```
Customer's WhatsApp ──► Meta (official WhatsApp API) ──► Our server ──► Anthropic (Claude: writes the reply, sorts conversations)
                                                          │         └─► OpenAI (voice messages only: speech to text)
                                                          ├─► ERP (stock checks, orders, e-invoices)
                                                          ├─► CRM (contacts, deals, and a copy of the conversation in the CRM inbox)
                                                          └── Workbench (where colleagues reply in person; sent on through our server and Meta)
```

The web chat does not go through Meta and does not accept voice messages. An anonymous chat window for websites is being built; on this demo system it will be used for testing only and is not open to the public. Letting a signed-in member look up their own orders and submit requests in that window is also being built and is **not switched on**: once it is, the member ID the website gives and the order details the business system returns will pass through this system, and the order details will be sent to Anthropic to write the answer; the raw details are not stored separately, but whatever the AI writes in its answer stays in the conversation record. This page will be updated before it is switched on. Letting a business's supervisor upload the company's own information for the AI (self-service content) is also being built and is **not switched on**: on this demo system it will only be tested with made-up material, never a real business's; what is stored, for how long and who receives it are the same as in [the production notice](data-flow-production.en.md#material-a-business-uploads-itself-self-service-content-not-switched-on). Workbench replies, conversation assignment and sorting only apply once a channel has been switched to the workbench and assignment turned on; copies go to the CRM only from a channel linked to the CRM (the demo number is linked).

## What is stored, where, and for how long

| Data | Where | Retention |
|---|---|---|
| Current conversation memory: phone number, name, language, last 20 exchanges, and the tool calls behind those replies (the input, and the first 2,000 characters of each result; may include names, phone numbers, addresses and orders) | Our server (Redis) | **Deleted automatically 7 days** after the last message |
| Full conversation log, input and output of every tool call, usage cost. The log starts with a customer's first message, even if they only looked at the menu and never picked a demo. For a location it keeps the place name, address and coordinates; for a contact card, the name and phone number on it (which may be someone else's) | Our server (MySQL) | **Not deleted automatically at present** |
| Customer accounts, orders, e-invoices | ERP | Kept as part of the ERP's business records |
| Contacts, deals, follow-up notes | CRM | Kept as part of the CRM's business records |
| Food orders, property viewing bookings, hotel bookings, support tickets (name, phone, address, stay dates, the problem the customer described) | Our server (MySQL) | Not deleted automatically at present |
| Server logs (contain phone numbers, and in some cases the customer's own words) | Our server | Rotated by size (about 30 MB at most), cleared on every system update |
| Database backups (everything in MySQL above) | Our server; a second copy in cloud storage, Cloudflare R2, which may be outside Malaysia | 7 days on our server; in R2 per the bucket's rule, **duration to be confirmed**. Content deleted by hand stays in the backups until those backups expire |
| Photos, PDFs and voice messages sent by customers | **Not written to disk.** Photos are used for that reply only; PDFs are held in memory, only the latest one per customer and those of at most 5 customers across the server, the least recently used going first, until the customer sends "menu" to start over or the server restarts; voice audio is discarded once transcribed | — |
| Handover and assignment status of each conversation: the customer's number or the user ID WhatsApp assigns, whether the AI or a colleague is replying, who it is assigned to, the previous colleague, when the customer last wrote; on a channel linked to the CRM, also the ID of the customer's owner in the CRM | Our server (MySQL) | Conversations on the demo number are sent to the CRM, and **those are not deleted automatically at present**. Any other is deleted by a daily cleanup once nobody is handling it and nothing has happened in it for the retention period: **12 months** by default, adjustable per client |
| Record of who took or transferred which conversation, or had it taken back, and when | Our server (MySQL) | Follows the conversation retention period, deleted daily once past it (the round in progress is kept) |
| In-page notices to colleagues (pointing to a conversation or group) | Our server (MySQL) | 30 days once read; unread ones follow the conversation retention period |
| Replies a colleague has written but not yet sent (once sent, the text moves to the full conversation log and only an ID and time stay here) | Our server (MySQL) | **Deleted automatically after 30 days** |
| Colleagues' workbench accounts: username, role (colleague or supervisor), whether it is an Acuven staff account, the linked CRM user ID (no names), online status. Passwords are kept only as a hash, never in plain text; accounts that sign in from the CRM have no password | Our server (MySQL) | Kept after an account is disabled (assignment records still refer to it); not deleted automatically at present |
| A supervisor's reminder number, registered with their own consent | Our server (MySQL) | Cleared when they opt out. If the supervisor messages the channel from that number, it appears in the conversation list like any customer's |
| Sign-in records: time, outcome, and hashes of the source address and username (not the originals) | Our server (MySQL) | **Deleted automatically after 90 days** |
| Sign-in sessions: only a hash of the token and its start and end times. The link used to open the workbench from the CRM is valid for one minute and works once | Our server (MySQL, Redis) | **Deleted automatically 30 days** after expiry or sign-out |
| The CRM's copy of conversations: every message (from the customer, the AI, the admin console and the workbench), handover status and delivery status, along with the customer's number, WhatsApp user ID and display name; a workbench reply carries which colleague sent it (their linked CRM user ID, never their workbench username) | CRM | **Not deleted automatically at present** |

## What third-party providers receive

| Provider | Purpose | What they receive | Provider's policy (from their official pages) |
|---|---|---|---|
| **Anthropic** (Claude) | Understand the question, write the reply; on channels with assignment turned on, decide which category a conversation needing a person belongs to | Conversation history, a summary of the customer record (phone number, name, etc.), ERP/CRM lookup results, photos and PDFs the customer sent. For sorting it gets only the customer's last 6 messages (up to 500 characters each), the reason the AI gave for handing over, and the client's list of categories (number, name, description) - no phone number or name | API data is **not used for training by default**; inputs and outputs are **deleted within 30 days**; content flagged for usage policy violations is kept for up to 2 years |
| **OpenAI** (gpt-transcribe) | Speech to text | Audio of voice messages | API data is **not used for training by default**; the documentation lists **no abuse-monitoring retention** for the transcription endpoint |
| **Meta** (WhatsApp) | Sending and receiving messages; on channels with assignment turned on, reminding supervisors | All WhatsApp messages and media, workbench replies included; supervisors' reminder numbers and the reminders sent to them, which contain only a group name - no customer name, number or message content | Messages and media are kept by Meta for at most **30 days** |
| **Cloudflare** (R2) | Storing database backups | Database backup files | Kept per Acuven's bucket rule |

None of these providers' servers are part of our system, and they may be located outside Malaysia.

**E-invoicing (LHDN MyInvois):** in the demo environment invoice validation is **simulated**, and no invoice data is sent to LHDN. Once MyInvois is switched on, the ERP submits the buyer's name, TIN, address, phone number and email to LHDN as LHDN requires.

## Who can see the data

- **Acuven's demo operators:** with the access key for the admin console, they can view every conversation and tool call on WhatsApp and in the demo web chat, take over a conversation, and reply on the bot's behalf. The same key opens the demo back office (`/admin`), which lists every food order, property viewing, hotel booking and support ticket with the names and phone numbers on them. The web chat needs the same key; without it the page does not open, so nobody can type in a phone number to pull up someone else's conversation
- **Acuven's operations staff:** can see colleagues' accounts, supervisors' reminder numbers and sign-in records
- **Server administrators:** have direct access to the databases, logs and backups on the server
- **Workbench colleagues** (only once a channel replies through the workbench): every active workbench account of the same company can see, and reply to, every conversation on that channel along with the customers' numbers; colleagues see one another's usernames, online status, and who took or transferred which conversation. A channel linked to the CRM is narrower: a colleague sees only the customers they own in the CRM, a supervisor sees them all, and a customer with no owner yet is visible to supervisors only. The CRM owner ID itself is never shown on screen
- **Anyone with an ERP or CRM account:** can see the customers, orders and follow-up notes the AI writes into those systems; CRM users can also see the conversation copies, within their CRM permissions - not just the contacts and deals
- The customer: sees their own conversation in WhatsApp, but not which colleague is replying

## Current limitations of the demo

This system is currently a **demo environment**. The points below fall short of production standards and would need to be addressed before a live deployment:

1. **The full conversation log is not deleted automatically**; it can only be deleted by us manually. The same goes, for now, for conversations sent to the CRM (customer numbers included) and for the CRM's copies of them
2. **Customers cannot delete their data themselves.** Requests to access, correct or delete personal data are handled manually by us. The public notice is at [chatbot.acuventech.com/privacy](https://chatbot.acuventech.com/privacy) - the page the Meta app's Privacy Policy and Data deletion URLs point at - and it tells customers to ask over WhatsApp; the bot hands every such request to a person rather than claiming to have deleted anything (since 2026-09-16)
3. **Lookups and orders are bound to the number the channel confirms.** The AI reads the ERP/CRM, places orders and issues invoices only for the WhatsApp number the message came from; another person's number, company name or customer id given in the chat finds nothing and orders nothing, and the AI hands the conversation to a colleague instead (since 2026-09-16). What this still assumes: **whoever is using that WhatsApp number is treated as that customer**, with no second check; and a customer who hides their number in WhatsApp cannot be identified at all, so we can only take their details and pass them to a colleague
4. The ERP and CRM in the demo environment are shared demo systems whose data is cleared from time to time. **Please do not enter real customer data**

## Sources for provider policies

- Anthropic data retention: https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data
- Anthropic model training: https://privacy.claude.com/en/articles/7996868-is-my-data-used-for-model-training
- OpenAI API data controls: https://developers.openai.com/api/docs/guides/your-data
- Meta WhatsApp Cloud API data privacy: https://developers.facebook.com/docs/whatsapp/cloud-api/overview/data-privacy-and-security/

*This notice describes how data moves through the system technically. It is not legal advice.*

// `open_conversations` and `check_filters`: the list of conversations (CHAT-TASK-106).
// `open_conversation`: one of them opened (CHAT-TASK-107).
// `check_follows`: the chat opened follows the changes (CHAT-TASK-108).
// `check_reply_closed`: the chat opened cannot be replied to in words (CHAT-TASK-109).
// `check_templates`: the chat opened has no template to send (CHAT-TASK-112).
//
// The acceptance tenant has two made-up chats, ZZ.ACCEPT0001 and ZZ.ACCEPT0002,
// left with AI (DESIGN_BROWSER_ACCEPTANCE.md, step 2). There may be more, so
// the rows are never counted. A row is the list item a number is shown in: found
// by the words on it, never by class names, and the same at any window width.
// The words are English, which the page shows the first time it is opened.
// Clicking a filter only reads; nothing is opened, picked up or sent. Opening a
// chat only reads it too: the backend counts it as something the account did,
// and nothing else. Following it only watches: the page asks for the changes
// itself, and the step counts the answers that worked by their status alone.
// The reply box is only looked at: nothing is typed in it, and nothing pressed.
// Use a template is pressed, which only reads the templates (an operation, as
// opening a chat is); then the dialog's Close, and nothing else.
import { fail } from '../lib/protocol.mjs'

const PAGE = '/workbench'
const CHATS = ['ZZ.ACCEPT0001', 'ZZ.ACCEPT0002']
const WITH_AI = 'With AI'
const ALL = 'All'
const MINE = 'Mine'
const NOTHING = 'Nothing here right now'

// The chat opened, and its six messages, oldest first, copied letter for letter from the second
// conversation in backend/app/tenancy/seed_acceptance.py, which made the two on the Demo.
const OPENED = 'ZZ.ACCEPT0002'
export const MESSAGES = [
  'Hi, do you deliver on public holidays?',
  'Hello! We deliver every day except on a few major public holidays. Anything else I can help with?',
  'Can I change the delivery time of an order I already placed?',
  'Yes, it can be changed up to a day before it is due. Which order would you like to change?',
  'I would rather talk to someone about it, please.',
  'Of course. I have noted your request, and a colleague will follow up here shortly.',
]

const LIST_WAIT_MS = 30_000
const CHAT_WAIT_MS = 30_000

// The page asks every 3 seconds; two answers that worked take some 6, the rest is for a slow link.
const CHANGES = '/api/workbench/changes'
const FOLLOW_WAIT_MS = 30_000
// The band the page shows while it cannot follow, word for word (`lost` in COPY-INBOX.md).
const LOST = 'Connection lost. New messages may be missing while we reconnect.'

// The reply box by its name, and the button that sends, word for word (`write` and `send` in COPY-INBOX.md).
// The customer of the acceptance tenant last wrote days ago, so the 24-hour window is always closed.
const REPLY_BOX = 'Write a reply…'
const SEND = 'Send'
const REPLY_WAIT_MS = 30_000

// The button that opens the dialog, what it says with no template, and the button under that, word for word
// (`use_tpl`, `tpl_none` and `close` in COPY-INBOX.md). The acceptance tenant has registered no template.
const USE_TEMPLATE = 'Use a template'
const NO_TEMPLATES = 'No templates yet'
const CLOSE = 'Close'
const TEMPLATES_WAIT_MS = 30_000
const CLOSE_WAIT_MS = 5_000

export async function openConversations(page) {
  // The sign-in leaves the page open, and the Worker takes its screenshot of that step now: opening the
  // page again at once leaves the screenshot without an answer, and the run without a verdict.
  // Only a list that does not show is worth a second look: one lost answer must not be the end of it.
  const shown = (await listed(page)) ?? (await openList(page))
  if (shown !== 'tagged') throw fail('assertion_failed')
  page.checkNothingThrew()
}

export async function checkFilters(page) {
  if ((await listed(page)) !== 'tagged') throw fail('assertion_failed')

  await pick(page, MINE)
  const emptied = await page.until(() => page.run(isEmptied, CHATS, NOTHING), LIST_WAIT_MS)
  page.checkNothingThrew()
  if (!emptied) throw fail('assertion_failed')

  await pick(page, ALL)
  if ((await listed(page)) !== 'tagged') throw fail('assertion_failed')
  page.checkNothingThrew()
}

// Click the row, then wait for the six messages to be laid out in the page, in their order. Narrower
// than 1000 pixels the chat covers the list, so nothing is looked for in the list once clicked; and a
// message only has to be laid out, not scrolled into sight.
export async function openConversation(page) {
  // As open_conversations: the page is opened again only when the row does not show.
  if (!(await rowShown(page)) && !(await openRow(page))) throw fail('assertion_failed')

  const clicked = await page.run((number) => {
    const shown = [...document.body.querySelectorAll('*')].find(
      (element) =>
        element.childElementCount === 0 && element.textContent.trim() === number && element.getClientRects().length > 0,
    )
    const button = shown?.closest('button') ?? shown?.closest('li')?.querySelector('button')
    if (!button || button.disabled) return false
    button.click()
    return true
  }, OPENED)
  page.checkNothingThrew()
  if (clicked !== true) throw fail('element_missing')

  const read = await page.until(() => page.run(messagesShown, MESSAGES), CHAT_WAIT_MS)
  page.checkNothingThrew()
  if (read !== 'in_order') throw fail('assertion_failed')
}

// On the chat open_conversation left open: wait for the page to have asked for the changes twice more and been
// answered with a 2xx, then the six messages must still be there, in their order, and no "connection lost" shown.
export async function checkFollows(page) {
  const before = page.succeeded('GET', CHANGES)
  const asked = await page.until(() => page.succeeded('GET', CHANGES) >= before + 2, FOLLOW_WAIT_MS)
  page.checkNothingThrew()
  if (!asked) throw fail('assertion_failed')

  if ((await page.run(messagesShown, MESSAGES)) !== 'in_order') throw fail('assertion_failed')
  if ((await page.run(isShown, LOST)) !== false) throw fail('assertion_failed')
  page.checkNothingThrew()
}

// On the chat open_conversation left open: one reply box laid out, by its name, and it is disabled; and no button
// that says Send can be pressed. Only looked at.
export async function checkReplyClosed(page) {
  const box = await page.until(() => page.run(replyBox, REPLY_BOX), REPLY_WAIT_MS)
  page.checkNothingThrew()
  if (box === undefined) throw fail('element_missing')
  if (box !== 'disabled') throw fail('assertion_failed')
  if ((await page.run(canPress, SEND)) !== false) throw fail('assertion_failed')
  page.checkNothingThrew()
}

// On the chat open_conversation left open: press the one Use a template laid out, wait for No templates yet, then
// press the one Close that says so; the dialog must then be gone, and its words with it.
export async function checkTemplates(page) {
  const offered = await page.until(() => page.run(canPress, USE_TEMPLATE), TEMPLATES_WAIT_MS)
  page.checkNothingThrew()
  if (offered === undefined) throw fail('element_missing')
  await pick(page, USE_TEMPLATE)

  const none = await page.until(() => page.run(isShown, NO_TEMPLATES), TEMPLATES_WAIT_MS)
  page.checkNothingThrew()
  if (none === undefined) throw fail('assertion_failed')

  await pick(page, CLOSE)
  const closed = await page.until(() => page.run(dialogGone, NO_TEMPLATES), CLOSE_WAIT_MS)
  page.checkNothingThrew()
  if (closed === undefined) throw fail('assertion_failed')
}

async function openList(page) {
  await page.open(PAGE)
  return listed(page)
}

/** Whether the row of the chat to open shows in time, with whatever tag. */
async function rowShown(page) {
  const shown = await page.until(() => page.run(rowsShown, [OPENED], WITH_AI), LIST_WAIT_MS)
  page.checkNothingThrew()
  return shown !== undefined
}

async function openRow(page) {
  await page.open(PAGE)
  return rowShown(page)
}

/** 'tagged' once both rows show, each with AI; 'untagged' when both show and one is not; undefined when not in time. */
async function listed(page) {
  const shown = await page.until(() => page.run(rowsShown, CHATS, WITH_AI), LIST_WAIT_MS)
  page.checkNothingThrew()
  return shown
}

/** Click the one button shown whose words are exactly `name`. */
async function pick(page, name) {
  const clicked = await page.run((words) => {
    const buttons = [...document.querySelectorAll('button')].filter(
      (button) => button.textContent.trim() === words && button.getClientRects().length > 0 && !button.disabled,
    )
    if (buttons.length !== 1) return false
    buttons[0].click()
    return true
  }, name)
  page.checkNothingThrew()
  if (clicked !== true) throw fail('element_missing')
}

/** Runs in the page. Null until a list item shows each number; then whether each also shows `tag`. */
function rowsShown(numbers, tag) {
  const shownWith = (root, words) =>
    [...root.querySelectorAll('*')].find(
      (element) =>
        element.childElementCount === 0 && element.textContent.trim() === words && element.getClientRects().length > 0,
    )
  const rows = numbers.map((number) => shownWith(document.body, number)?.closest('li'))
  if (rows.some((row) => !row)) return null
  return rows.every((row) => shownWith(row, tag)) ? 'tagged' : 'untagged'
}

/**
 * Runs in the page. Null until each text is the whole of an element laid out in the page; then 'in_order' when
 * they come one after another in it as given, else 'out_of_order'.
 */
function messagesShown(texts) {
  const laidOut = [...document.body.querySelectorAll('*')].filter(
    (element) => element.childElementCount === 0 && element.getClientRects().length > 0,
  )
  const found = texts.map((text) => laidOut.find((element) => element.textContent.trim() === text))
  if (found.some((element) => !element)) return null
  const inOrder = found.every(
    (element, index) =>
      index === 0 || Boolean(found[index - 1].compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING),
  )
  return inOrder ? 'in_order' : 'out_of_order'
}

/** Runs in the page. Whether `words` are the whole of an element laid out in the page. */
function isShown(words) {
  return [...document.body.querySelectorAll('*')].some(
    (element) => element.childElementCount === 0 && element.textContent.trim() === words && element.getClientRects().length > 0,
  )
}

/**
 * Runs in the page. Null until a text field named `name` is laid out; then 'disabled' when there is one and it is,
 * 'enabled' when it is not, 'many' when there is more than one.
 */
function replyBox(name) {
  const boxes = [...document.querySelectorAll('textarea, input, [contenteditable]')].filter(
    (element) => element.getAttribute('aria-label') === name && element.getClientRects().length > 0,
  )
  if (boxes.length === 0) return null
  if (boxes.length > 1) return 'many'
  const [box] = boxes
  return box.disabled === true || box.getAttribute('aria-disabled') === 'true' ? 'disabled' : 'enabled'
}

/** Runs in the page. Whether a button laid out says exactly `words` and is neither disabled nor marked so. */
function canPress(words) {
  return [...document.querySelectorAll('button, [role="button"]')].some(
    (button) =>
      button.textContent.trim() === words &&
      button.getClientRects().length > 0 &&
      !button.disabled &&
      button.getAttribute('aria-disabled') !== 'true',
  )
}

/** Runs in the page. True once no dialog is laid out, open or not, and `words` no longer show. */
function dialogGone(words) {
  const dialogs = [...document.querySelectorAll('dialog, [role="dialog"], [role="alertdialog"]')].filter(
    (element) => element.getClientRects().length > 0,
  )
  const shown = [...document.body.querySelectorAll('*')].some(
    (element) => element.childElementCount === 0 && element.textContent.trim() === words && element.getClientRects().length > 0,
  )
  return dialogs.length === 0 && !shown
}

/** Runs in the page. True once no number shows and `words` do. */
function isEmptied(numbers, words) {
  const shows = (text) =>
    [...document.body.querySelectorAll('*')].some(
      (element) =>
        element.childElementCount === 0 && element.textContent.trim() === text && element.getClientRects().length > 0,
    )
  return numbers.every((number) => !shows(number)) && shows(words)
}

// `check_unassigned`: with no number that assigns chats by itself, nothing of the assignment shows (CHAT-TASK-113).
//
// The acceptance tenant's numbers do not assign chats, and its account may not go online
// (DESIGN_BROWSER_ACCEPTANCE.md, B-4), so the row online or away is never seen there: what is checked is that
// nothing was added. The page asks for the changes itself; once two more have been answered with a 2xx, the first
// answer long drawn when the second comes, no button in the whole document, a button element or anything whose role
// is button, laid out or not, says exactly one of the six words below. Only looked at: nothing is pressed.
//
// `open_notices`: the alerts open and close (CHAT-TASK-119).
//
// The acceptance account is an agent's, on numbers that do not assign chats, so it has no alert. The one button
// laid out whose name for a screen reader is exactly Alerts is pressed, which only reads the alerts (no operation);
// they must then say You’re all caught up. The one button laid out named exactly Close is pressed, and the alerts
// must then be gone, no dialog laid out and their words no longer shown. Nothing else is pressed.
import { fail } from '../lib/protocol.mjs'

const CHANGES = '/api/workbench/changes'
// The page asks every 3 seconds; two answers that worked take some 6, the rest is for a slow link.
const FOLLOW_WAIT_MS = 30_000

// Word for word, `go_on`, `go_off`, `queue`, `take`, `transfer` and `assign` in COPY-ASSIGN.md.
export const ASSIGNING = ['Go online', 'Set as away', 'Queue', 'Take this chat', 'Transfer', 'Assign']

// Word for word, `alerts` and `no_alerts` in COPY-ASSIGN.md, and `close` in COPY-INBOX.md.
export const ALERTS = 'Alerts'
export const CAUGHT_UP = 'You’re all caught up'
const CLOSE = 'Close'
const BELL_WAIT_MS = 30_000
const ALERTS_WAIT_MS = 30_000
const CLOSE_WAIT_MS = 5_000

export async function openNotices(page) {
  await press(page, ALERTS, BELL_WAIT_MS)
  const shown = await page.until(() => page.run(isShown, CAUGHT_UP), ALERTS_WAIT_MS)
  page.checkNothingThrew()
  if (!shown) throw fail('assertion_failed')

  await press(page, CLOSE, CLOSE_WAIT_MS)
  const closed = await page.until(() => page.run(dialogGone, CAUGHT_UP), CLOSE_WAIT_MS)
  page.checkNothingThrew()
  if (!closed) throw fail('assertion_failed')
}

/** Press the one button named `name`, once there is exactly one in time. */
async function press(page, name, limitMs) {
  const pressed = await page.until(() => page.run(pressNamed, name), limitMs)
  page.checkNothingThrew()
  if (pressed !== true) throw fail('element_missing')
}

/**
 * Runs in the page. Clicks the one button laid out, neither disabled nor marked so, whose name for a screen reader
 * -- its aria-label, else its words -- is exactly `name`; false, and nothing clicked, unless there is exactly one.
 */
function pressNamed(name) {
  const named = [...document.querySelectorAll('button, [role="button"]')].filter((button) => {
    const label = button.getAttribute('aria-label')
    const said = label === null ? button.textContent.trim() : label.trim()
    return (
      said === name &&
      button.getClientRects().length > 0 &&
      !button.disabled &&
      button.getAttribute('aria-disabled') !== 'true'
    )
  })
  if (named.length !== 1) return false
  named[0].click()
  return true
}

/** Runs in the page. Whether `words` are the whole of an element laid out in the page. */
function isShown(words) {
  return [...document.body.querySelectorAll('*')].some(
    (element) => element.childElementCount === 0 && element.textContent.trim() === words && element.getClientRects().length > 0,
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

export async function checkUnassigned(page) {
  const before = page.succeeded('GET', CHANGES)
  const asked = await page.until(() => page.succeeded('GET', CHANGES) >= before + 2, FOLLOW_WAIT_MS)
  page.checkNothingThrew()
  if (!asked) throw fail('assertion_failed')

  if ((await page.run(buttonSaying, ASSIGNING)) !== false) throw fail('assertion_failed')
  page.checkNothingThrew()
}

/** Runs in the page. Whether any button in the document says exactly one of `words`. */
function buttonSaying(words) {
  return [...document.querySelectorAll('button, [role="button"]')].some((button) =>
    words.includes(button.textContent.trim()),
  )
}

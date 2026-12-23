// `check_no_settings`: a colleague has no way into the settings (CHAT-TASK-120).
//
// The acceptance account is an agent's, and only a supervisor's header and account menu have Settings. The page
// asks for the changes itself; once two more have been answered with a 2xx, the first answer long drawn when the
// second comes, no button in the whole document, a button element or anything whose role is button, laid out or
// not, says exactly Settings. Narrow, the rest of the header is in the account menu, on the page only while open:
// when there is one button laid out whose name for a screen reader begins with Your account, it is pressed, which
// only opens the menu, and once a dialog is laid out the document is looked at again; then the one button laid out
// named exactly Close is pressed, and the menu must be gone, no dialog laid out. Nothing else is pressed.
import { fail } from '../lib/protocol.mjs'

const CHANGES = '/api/workbench/changes'
// As check_unassigned: two answers that worked take some 6 seconds, the rest is for a slow link.
const FOLLOW_WAIT_MS = 30_000
const MENU_WAIT_MS = 5_000
const CLOSE_WAIT_MS = 5_000

// Word for word, `set` in COPY-SETTINGS.md, `account` and `close` in COPY-INBOX.md.
export const SETTINGS = 'Settings'
export const ACCOUNT = 'Your account'
const CLOSE = 'Close'

export async function checkNoSettings(page) {
  const before = page.succeeded('GET', CHANGES)
  const asked = await page.until(() => page.succeeded('GET', CHANGES) >= before + 2, FOLLOW_WAIT_MS)
  page.checkNothingThrew()
  if (!asked) throw fail('assertion_failed')

  if ((await page.run(buttonSaying, SETTINGS)) !== false) throw fail('assertion_failed')
  page.checkNothingThrew()

  // Wide, there is no account button, and the header was all there was to look at.
  const opened = await page.run(pressAccount, ACCOUNT)
  page.checkNothingThrew()
  if (opened === 'none') return
  if (opened !== 'pressed') throw fail('assertion_failed')

  const shown = await page.until(() => page.run(dialogShown), MENU_WAIT_MS)
  page.checkNothingThrew()
  if (!shown) throw fail('element_missing')
  if ((await page.run(buttonSaying, SETTINGS)) !== false) throw fail('assertion_failed')
  page.checkNothingThrew()

  const pressed = await page.until(() => page.run(pressNamed, CLOSE), CLOSE_WAIT_MS)
  page.checkNothingThrew()
  if (pressed !== true) throw fail('element_missing')
  const closed = await page.until(() => page.run(dialogGone), CLOSE_WAIT_MS)
  page.checkNothingThrew()
  if (!closed) throw fail('assertion_failed')
}

/** Runs in the page. Whether any button in the document says exactly `words`. */
function buttonSaying(words) {
  return [...document.querySelectorAll('button, [role="button"]')].some((button) => button.textContent.trim() === words)
}

/**
 * Runs in the page. Clicks the one button laid out, neither disabled nor marked so, whose aria-label begins with
 * `start`: 'pressed'; 'none', and nothing clicked, when there is none; 'many', and nothing clicked, past one.
 */
function pressAccount(start) {
  const named = [...document.querySelectorAll('button, [role="button"]')].filter(
    (button) =>
      (button.getAttribute('aria-label') ?? '').trim().startsWith(start) &&
      button.getClientRects().length > 0 &&
      !button.disabled &&
      button.getAttribute('aria-disabled') !== 'true',
  )
  if (named.length !== 1) return named.length === 0 ? 'none' : 'many'
  named[0].click()
  return 'pressed'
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

/** Runs in the page. True once a dialog is laid out. */
function dialogShown() {
  return [...document.querySelectorAll('dialog, [role="dialog"], [role="alertdialog"]')].some(
    (element) => element.getClientRects().length > 0,
  )
}

/** Runs in the page. True once no dialog is laid out, open or not. */
function dialogGone() {
  return [...document.querySelectorAll('dialog, [role="dialog"], [role="alertdialog"]')].every(
    (element) => element.getClientRects().length === 0,
  )
}

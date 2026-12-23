// `check_unassigned`: with no number that assigns chats by itself, nothing of the assignment shows (CHAT-TASK-113).
//
// The acceptance tenant's numbers do not assign chats, and its account may not go online
// (DESIGN_BROWSER_ACCEPTANCE.md, B-4), so the row online or away is never seen there: what is checked is that
// nothing was added. The page asks for the changes itself; once two more have been answered with a 2xx, the first
// answer long drawn when the second comes, no button in the whole document, a button element or anything whose role
// is button, laid out or not, says exactly one of the six words below. Only looked at: nothing is pressed.
import { fail } from '../lib/protocol.mjs'

const CHANGES = '/api/workbench/changes'
// The page asks every 3 seconds; two answers that worked take some 6, the rest is for a slow link.
const FOLLOW_WAIT_MS = 30_000

// Word for word, `go_on`, `go_off`, `queue`, `take`, `transfer` and `assign` in COPY-ASSIGN.md.
export const ASSIGNING = ['Go online', 'Set as away', 'Queue', 'Take this chat', 'Transfer', 'Assign']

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

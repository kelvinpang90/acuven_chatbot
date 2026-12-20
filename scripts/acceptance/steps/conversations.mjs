// `open_conversations` and `check_filters`: the list of conversations (CHAT-TASK-106).
//
// The acceptance tenant has two made-up chats, ZZ.ACCEPT0001 and ZZ.ACCEPT0002,
// left with AI (DESIGN_BROWSER_ACCEPTANCE.md, step 2). There may be more, so
// the rows are never counted. A row is the list item a number is shown in: found
// by the words on it, never by class names, and the same at any window width.
// The words are English, which the page shows the first time it is opened.
// Clicking a filter only reads; nothing is opened, picked up or sent.
import { fail } from '../lib/protocol.mjs'

const PAGE = '/workbench'
const CHATS = ['ZZ.ACCEPT0001', 'ZZ.ACCEPT0002']
const WITH_AI = 'With AI'
const ALL = 'All'
const MINE = 'Mine'
const NOTHING = 'Nothing here right now'

const LIST_WAIT_MS = 30_000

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

async function openList(page) {
  await page.open(PAGE)
  return listed(page)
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

/** Runs in the page. True once no number shows and `words` do. */
function isEmptied(numbers, words) {
  const shows = (text) =>
    [...document.body.querySelectorAll('*')].some(
      (element) =>
        element.childElementCount === 0 && element.textContent.trim() === text && element.getClientRects().length > 0,
    )
  return numbers.every((number) => !shows(number)) && shows(words)
}

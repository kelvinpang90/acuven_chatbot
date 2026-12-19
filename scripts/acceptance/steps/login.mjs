// `login`: sign in to the workbench as the acceptance account.
//
// The page is found by what CHAT-TASK-092 and 104 fix about it: the address, the
// fields' autocomplete values, and the username shown once signed in. Not by its
// wording, which follows the language, nor by class names.
import { fail } from '../lib/protocol.mjs'

const PAGE = '/workbench'
const SESSION = '/api/workbench/session'
const TENANT = 'input[autocomplete="organization"]'
const USERNAME = 'input[autocomplete="username"]'
const PASSWORD = 'input[autocomplete="current-password"]'

const FORM_WAIT_MS = 20_000
const PAGE_WAIT_MS = 30_000
const LOGIN_WAIT_MS = 30_000

export async function login(page, { tenant, username, password }) {
  // A second look does no harm, and a failed acceptance cannot be run again: one lost
  // answer to the page's own question must not be the end of it.
  const form = (await openForm(page)) ?? (await openForm(page))
  // Also what a workbench that is switched off looks like: a card, and no form.
  if (!form) throw fail('element_missing')

  await page.type(TENANT, tenant)
  await page.type(USERNAME, username)
  await page.type(PASSWORD, password)
  const submitted = await page.run((field) => {
    const button = document.querySelector(field)?.form?.querySelector('button[type="submit"], button:not([type])')
    if (!button || button.disabled) return false
    button.click()
    return true
  }, PASSWORD)
  if (submitted !== true) throw fail('element_missing')

  // Once only: a wrong password tried again and again locks out the account and its network.
  const status = await page.until(() => page.answered('POST', SESSION), LOGIN_WAIT_MS)
  if (status !== 200) throw fail('login_failed')

  await checkSignedIn(page, username)
  // The answer to the login is enough for the page to greet us. Opened again, it has only the cookie.
  // And a second look, as at the form: this only reads, and submits nothing.
  await page.open(PAGE)
  if ((await look(page, username)) === 'signed in') return
  await page.open(PAGE)
  await checkSignedIn(page, username)
}

async function openForm(page) {
  await page.open(PAGE)
  const form = await page.until(
    () => page.run((fields) => fields.every((field) => document.querySelector(field)), [TENANT, USERNAME, PASSWORD]),
    FORM_WAIT_MS,
  )
  page.checkNothingThrew()
  return form
}

async function look(page, username) {
  const shown = await page.until(() => page.run(whatIsShown, username.trim()), PAGE_WAIT_MS)
  page.checkNothingThrew()
  return shown
}

async function checkSignedIn(page, username) {
  const shown = await look(page, username)
  // Still on its temporary password: only a person may choose the new one.
  if (shown === 'new password') throw fail('login_failed')
  if (shown !== 'signed in') throw fail('assertion_failed')
}

/** Runs in the page. 'signed in' once the form is gone and the username is on the page. */
function whatIsShown(username) {
  if (document.querySelector('input[autocomplete="new-password"]')) return 'new password'
  if (document.querySelector('input[type="password"]')) return null
  const named = [...document.querySelectorAll('body *')].some(
    (element) =>
      element.childElementCount === 0 &&
      element.textContent.trim().toLowerCase() === username.toLowerCase() &&
      element.getClientRects().length > 0,
  )
  return named ? 'signed in' : null
}

// The acceptance script, unchanged, in a real browser, against a made-up workbench:
//
//   node --test scripts/acceptance/workbench.test.mjs
//
// Needs Chrome and openssl. The made-up page follows what CHAT-TASK-092, 104, 106, 107,
// 108, 109, 112, 113, 119 and 120 fix about the real one; that the real one is like that is only
// known from a run against the Demo (local.mjs).
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs'
import { createServer } from 'node:https'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import process from 'node:process'
import { after, before, describe, it } from 'node:test'
import { runOnce } from './local.mjs'
import { ALERTS, ASSIGNING, CAUGHT_UP } from './steps/assignment.mjs'
import { MESSAGES } from './steps/conversations.mjs'
import { SETTINGS } from './steps/settings.mjs'

const CHROME = [
  process.env.CHROME_PATH,
  '/usr/bin/google-chrome',
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
].find((path) => path && existsSync(path))

const HOST = 'workbench.test'
const OTHER_HOST = 'elsewhere.test'
const ACCOUNT = { tenant: 'made-up-tenant', username: 'made.up', password: 'a "made-up" pässword\\' }

const FORM = `<form>
  <input autocomplete="organization"><input autocomplete="username">
  <input type="password" autocomplete="current-password"><button type="submit">Sign in</button>
</form>`

/** The page: as the real one, it asks who is signed in, and shows the form or what `signedIn(username)` gives. */
const workbench = (signedIn) => `<!doctype html><title>made up</title>
<div id="root"></div>
<script>
  const root = document.querySelector('#root')
  const show = (session) => (root.innerHTML = (${signedIn})(session.username))
  const ask = (more) => fetch('/api/workbench/session', more)
  ask().then(async (answer) => {
    if (answer.ok) return show(await answer.json())
    if (answer.status !== 401) return (root.textContent = 'Can’t connect')
    root.innerHTML = \`${FORM}\`
    document.querySelector('form').addEventListener('submit', async (event) => {
      event.preventDefault()
      const [tenant, username, password] = [...document.querySelectorAll('input')].map((field) => field.value)
      const headers = { 'Content-Type': 'application/json' }
      const login = await ask({ method: 'POST', headers, body: JSON.stringify({ tenant, username, password }) })
      if (login.ok) show(await login.json())
    })
  })
</script>`

const HOME = workbench((username) => `<header><span title="${username}">${username}</span></header><h1>Inbox</h1>`)

/**
 * A row of the made-up list, as CHAT-TASK-106 and 107 fix it: a list item with the number, the time and the tag,
 * on a button that opens the chat.
 */
const row = (number, tag) =>
  `<li><button type="button" onclick="openChat()"><span>${number}</span><span>2:09 pm</span><span>${tag}</span></button></li>`
const CHATS = `<ul>${row('+60100000003', 'With you')}${row('ZZ.ACCEPT0001', 'With AI')}${row('ZZ.ACCEPT0002', 'With AI')}</ul>`
const NOTHING = '<h2>Nothing here right now</h2><p>New WhatsApp chats show up on their own.</p>'

/** The reply box of a chat whose 24-hour window has closed, as CHAT-TASK-109 fixes it: there, and disabled. */
const CLOSED_BOX = '<textarea aria-label="Write a reply…" placeholder="Replies are closed" disabled></textarea>'

const CROSS = '<svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"></path></svg>'

/**
 * Use a template under a closed reply box, as CHAT-TASK-112 fixes it for a tenant with no template: pressed, the
 * browser's dialog, which says so after a moment of reading, with a cross named Close and a Close under the words.
 * `closes`: whether the two close it; `words`: what it says.
 */
const templates = ({ closes = true, words = 'No templates yet' } = {}) => {
  const close = closes ? "document.querySelector('#tpl').close()" : ''
  return (
    `${CLOSED_BOX}<button type="button" onclick="setTimeout(() => document.querySelector('#tpl').showModal(), 300)">` +
    'Use a template</button><dialog id="tpl" aria-label="Send a template"><h2>Send a template</h2>' +
    `<button type="button" aria-label="Close" onclick="${close}">${CROSS}</button><h2>${words}</h2>` +
    `<p>This number has no approved templates.</p><button type="button" onclick="${close}">Close</button></dialog>`
  )
}

const BELL =
  '<svg aria-hidden="true" width="21" height="21" viewBox="0 0 24 24"><path d="M6 9a6 6 0 0 1 12 0c0 6 2.5 7 2.5 7h-17S6 15 6 9M10 20a2.3 2.3 0 0 0 4 0"></path></svg>'

/**
 * The page signed in with the alerts' bell, as CHAT-TASK-119 fixes it for an account with none: a button with no
 * words of its own, named `bell` for a screen reader, which opens the browser's dialog after a moment of reading.
 * It says `words`, with a cross named Close; `closes`: whether the cross closes it.
 */
const alerts = ({ bell = ALERTS, words = CAUGHT_UP, closes = true } = {}) => {
  const close = closes ? "document.querySelector('#alerts').close()" : ''
  const rest =
    `<button type="button" aria-label="${bell}" title="Alerts" ` +
    `onclick="setTimeout(() => document.querySelector('#alerts').showModal(), 300)">${BELL}</button></header>` +
    `<dialog id="alerts" aria-label="Alerts"><h2>Alerts</h2><button type="button" aria-label="Close" onclick="${close}">` +
    `${CROSS}</button><h2>${words}</h2><p>We’ll tell you here when something needs you.</p></dialog>`
  // Given as the source of the function the page runs, which knows nothing of this file.
  return workbench(`(username) => '<header><span>' + username + '</span>' + ${JSON.stringify(rest)}`)
}

/**
 * The page signed in, a colleague's, as CHAT-TASK-120 fixes it: asking for the changes 3 seconds after each answer,
 * `header` in its header. `narrow`: an account button named for a screen reader Your account: and the username,
 * which puts the account menu on the page, `menu` among its buttons, in the browser's dialog, with a cross named
 * Close; `closes`, whether the cross closes it and takes the menu off the page.
 */
function colleague({ header = '', menu = '', narrow = false, closes = true } = {}) {
  const opener = narrow
    ? `<button type="button" aria-label="Your account: ${ACCOUNT.username}" onclick="openMenu()">${ACCOUNT.username}</button>`
    : ''
  const rest = `${header}${opener}</header><dialog id="menu" aria-label="Your account"></dialog>`
  const sheet =
    `<button type="button" aria-label="Close" onclick="closeMenu()">${CROSS}</button>` +
    `<button type="button">Change password</button>${menu}<button type="button">Sign out</button>`
  // Given as the source of the function the page runs, which knows nothing of this file.
  const shell = `(username) => (setTimeout(window.follow, 3000), '<header><span>' + username + '</span>' + ${JSON.stringify(rest)})`
  return `${workbench(shell)}<script>
  window.openMenu = () => {
    const menu = document.querySelector('#menu')
    menu.innerHTML = ${JSON.stringify(sheet)}
    menu.showModal()
  }
  window.closeMenu = () => {
    if (!${JSON.stringify(closes)}) return
    const menu = document.querySelector('#menu')
    menu.close()
    menu.innerHTML = ''
  }
  window.follow = async () => {
    await fetch('/api/workbench/changes?since=2026-12-20T15%3A00%3A00.000%2B08%3A00').catch(() => null)
    setTimeout(window.follow, 3000)
  }
</script>`
}

/** The chat opened: its number, `texts` in a box too short to show them all at once, and `reply` under them. */
const said = (texts, reply = CLOSED_BOX) =>
  `<section><h1>ZZ.ACCEPT0002</h1><div style="height: 120px; overflow: auto">${texts
    .map((text) => `<p>${text}</p>`)
    .join('')}</div>${reply}</section>`

const LOST = 'Connection lost. New messages may be missing while we reconnect.'

/**
 * The page signed in, with the list under the filters All and Mine: `all` and `mine` are what each shows, after a
 * moment of reading, and `chat` what a row opens, the list taken off the page as a narrow window covers it. The
 * shell reads them from the page, as it runs there. As CHAT-TASK-108 fixes it, the shell asks for the changes 3
 * seconds after each answer, and shows `LOST` under the header after two failures in a row until one works;
 * `lost` shows it all along, and `forget` takes the chat's last message away with each answer that works once
 * the chat has been open a second. `drawn` is put above the filters with each answer that works, as the row online
 * or away of CHAT-TASK-113 would be, from the changes.
 */
function inbox({ all = CHATS, mine = NOTHING, chat = said(MESSAGES), lost = false, forget = false, drawn = '' } = {}) {
  const shell = (username) => {
    setTimeout(() => window.follow(), 3000)
    return (
      `<header><span>${username}</span></header>${window.band ? `<div role="status">${window.lostWords}</div>` : ''}` +
      '<div id="top"></div>' +
      `<button type="button" onclick="pick('All')">All</button><button type="button" onclick="pick('Mine')">Mine</button>` +
      `<main>${window.views.All}</main>`
    )
  }
  return `${workbench(shell)}<script>
  window.drawn = ${JSON.stringify(drawn)}
  window.views = ${JSON.stringify({ All: all, Mine: mine })}
  window.chat = ${JSON.stringify(chat)}
  window.band = ${JSON.stringify(lost)}
  window.lostWords = ${JSON.stringify(LOST)}
  window.pick = (name) => {
    const main = document.querySelector('main')
    main.innerHTML = '<ul aria-busy="true"><li></li></ul>'
    setTimeout(() => (main.innerHTML = window.views[name]), 300)
  }
  window.openChat = () => {
    document.querySelector('main').style.display = 'none'
    setTimeout(() => {
      document.querySelector('#root').insertAdjacentHTML('beforeend', window.chat)
      window.chatAt = Date.now()
    }, 300)
  }
  let failures = 0
  window.follow = async () => {
    const answer = await fetch('/api/workbench/changes?since=2026-12-20T15%3A00%3A00.000%2B08%3A00').catch(() => null)
    failures = answer && answer.ok ? 0 : failures + 1
    if (failures === 0) document.querySelector('#top').innerHTML = window.drawn
    const header = document.querySelector('header')
    const band = document.querySelector('#lost')
    if (failures >= 2 && !band) header.insertAdjacentHTML('afterend', '<div id="lost" role="status">' + window.lostWords + '</div>')
    if (failures === 0) band?.remove()
    // Not in the moment open_conversation looks at the chat, which a second is more than enough for.
    if (failures === 0 && ${JSON.stringify(forget)} && Date.now() - window.chatAt > 1000) {
      document.querySelector('section div p:last-child')?.remove()
    }
    setTimeout(window.follow, 3000)
  }
</script>`
}

/** The texts of the messages of the second made-up conversation in the seed, oldest first. */
function seeded() {
  const seed = readFileSync(new URL('../../backend/app/tenancy/seed_acceptance.py', import.meta.url), 'utf8')
  const second = seed.slice(seed.indexOf('"ZZ.ACCEPT0002",'))
  return [...second.matchAll(/Line\((?:USER|ASSISTANT), "((?:[^"\\]|\\.)*)"/g)].slice(0, 6).map((match) => match[1])
}

const LIST_STEPS = ['login', 'open_conversations', 'check_filters']

let files
let tls

before(() => {
  assert.ok(CHROME, 'no Chrome found; set CHROME_PATH')
  files = mkdtempSync(join(tmpdir(), 'acceptance-tls-'))
  const key = join(files, 'key.pem')
  const cert = join(files, 'cert.pem')
  const request = ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', `/CN=${HOST}`]
  execFileSync('openssl', [...request, '-keyout', key, '-out', cert], { stdio: 'ignore' })
  tls = { key: readFileSync(key), cert: readFileSync(cert) }
})

after(() => files && rmSync(files, { recursive: true, force: true }))

/**
 * One run against a made-up workbench: what the script printed, the logins the page sent, and how many times
 * the page was opened. `page` may be a function: what to serve the nth time.
 * `lost`: how many times the page's first question goes unanswered, and `lostAfter`, how many times once
 * signed in; `cookie`: whether a login gives one; `elsewhere`: the page sends the browser on to another host;
 * `changesStatus`: what the changes are answered with, and `changes`, how many times they were asked.
 */
async function run({
  page = HOME,
  pageStatus = 200,
  loginStatus = 200,
  steps = ['login'],
  away = false,
  lost = 0,
  lostAfter = 0,
  elsewhere = false,
  cookie = true,
  changesStatus = 200,
  line,
} = {}) {
  const logins = []
  let opened = 0
  let changes = 0
  const answer = (response, status, headers) =>
    response
      .writeHead(status, { 'Content-Type': 'application/json', ...headers })
      .end(JSON.stringify({ username: ACCOUNT.username }))
  const server = createServer(tls, async (request, response) => {
    if (request.method === 'POST' && request.url === '/api/workbench/session') {
      let body = ''
      for await (const chunk of request) body += chunk
      logins.push(JSON.parse(body))
      answer(response, loginStatus, cookie ? { 'Set-Cookie': '__Host-made-up=1; HttpOnly; Path=/; SameSite=Strict; Secure' } : {})
    } else if (request.url === '/api/workbench/session') {
      const signedIn = request.headers.cookie === '__Host-made-up=1'
      if (signedIn ? lostAfter-- > 0 : lost-- > 0) answer(response, 502)
      else answer(response, signedIn ? 200 : 401)
    } else if (request.url.startsWith('/api/workbench/changes?')) {
      changes += 1
      response.writeHead(changesStatus, { 'Content-Type': 'application/json' }).end('{}')
    } else if (elsewhere && request.headers.host === HOST) {
      response.writeHead(302, { Location: `https://${OTHER_HOST}/workbench` }).end()
    } else if (request.url === '/workbench') {
      opened += 1
      const html = typeof page === 'function' ? page(opened) : page
      response.writeHead(pageStatus, { 'Content-Type': 'text/html; charset=utf-8' }).end(html)
    } else {
      response.writeHead(404).end()
    }
  })
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  const stop = () =>
    new Promise((resolve) => {
      server.close(resolve)
      server.closeAllConnections()
    })
  if (away) await stop()
  try {
    const { code, output, errors, profile } = await runOnce({
      chrome: CHROME,
      host: HOST,
      steps,
      credentials: ACCOUNT,
      browserArgs: [
        `--host-resolver-rules=${[HOST, OTHER_HOST].map((name) => `MAP ${name}:443 127.0.0.1:${port}`).join(', ')}`,
        '--ignore-certificate-errors',
      ],
      line,
    })
    // Whatever the run was: nothing beside the contract's lines, and no cookie left on the disk.
    assert.equal(errors, '')
    const left = existsSync(profile) ? readdirSync(profile, { recursive: true }) : []
    assert.deepEqual(left.filter((name) => name.includes('Cookies')), [])
    return { code, lines: output.trimEnd().split('\n'), logins, opened, changes }
  } finally {
    if (!away) await stop()
  }
}

const failed = (step, code) => [`ACCEPTANCE_VERDICT: FAIL ${step} ${code}`]

// Side by side, more than there are cores: most of the time goes to some twenty that wait out the script's own 30 to 60 seconds.
describe('the acceptance script', { concurrency: 8 }, () => {
  it('a workbench that is switched off, or a blank page, has no form', async () => {
    const { lines, logins } = await run({ page: '<!doctype html><h1>Nothing to sign in to yet</h1>' })
    assert.deepEqual(lines, failed('login', 'element_missing'))
    assert.deepEqual(logins, [])
  })

  it('somebody else signed in is not a pass', async () => {
    const page = workbench((username) => `<span>${username}.else</span>`)
    assert.deepEqual((await run({ page })).lines, failed('login', 'assertion_failed'))
  })

  it('a username that is in the page but hidden is not a pass', async () => {
    const page = workbench((username) => `<span style="display: none">${username}</span>`)
    assert.deepEqual((await run({ page })).lines, failed('login', 'assertion_failed'))
  })

  it('a username beside a password field is not a pass', async () => {
    const page = workbench((username) => `<span>${username}</span><input type="password">`)
    assert.deepEqual((await run({ page })).lines, failed('login', 'assertion_failed'))
  })

  it('a login that leaves no session is not a pass', async () => {
    const { lines, logins } = await run({ cookie: false })
    assert.deepEqual(lines, failed('login', 'assertion_failed'))
    assert.equal(logins.length, 1)
  })

  it('opens the page a second time when its first question is lost', async () => {
    const { lines, logins } = await run({ lost: 1 })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', 'ACCEPTANCE_VERDICT: PASS'])
    assert.equal(logins.length, 1)
  })

  it('opens the page once more when a question is lost after signing in, and submits nothing again', async () => {
    const { lines, logins } = await run({ lostAfter: 1 })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', 'ACCEPTANCE_VERDICT: PASS'])
    assert.equal(logins.length, 1)
  })

  it('types nothing into a page of another host', async () => {
    const { lines, logins } = await run({ elsewhere: true })
    assert.deepEqual(lines, failed('login', 'navigation_failed'))
    assert.deepEqual(logins, [])
  })

  it('a field that does not take the whole text is not submitted', async () => {
    const page = HOME.replace('type="password"', 'type="password" maxlength="5"')
    const { lines, logins } = await run({ page })
    assert.deepEqual(lines, failed('login', 'assertion_failed'))
    assert.deepEqual(logins, [])
  })

  it('signs in once, with exactly the account given, and prints only the contract', async () => {
    const { code, lines, logins } = await run()
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', 'ACCEPTANCE_VERDICT: PASS'])
    assert.equal(code, 0)
    assert.deepEqual(logins, [ACCOUNT])
  })

  it('a refused login fails, and is not tried again', async () => {
    const { code, lines, logins } = await run({ loginStatus: 401 })
    assert.deepEqual(lines, failed('login', 'login_failed'))
    assert.equal(code, 1)
    assert.equal(logins.length, 1)
  })

  it('a temporary password is left for a person to change', async () => {
    const page = workbench(() => '<input type="password" autocomplete="new-password">')
    assert.deepEqual((await run({ page })).lines, failed('login', 'login_failed'))
  })

  it('a page whose script throws is not a pass, before or after signing in', async () => {
    const before = `${HOME}<script>throw new Error('made up')</script>`
    const after = workbench((username) => {
      setTimeout(() => {
        throw new Error('made up')
      })
      return `<span>${username}</span>`
    })
    const early = await run({ page: before })
    assert.deepEqual(early.lines, failed('login', 'page_error'))
    assert.deepEqual(early.logins, [])
    assert.deepEqual((await run({ page: after })).lines, failed('login', 'page_error'))
  })

  it('tells a server that is away from one that answers wrongly', async () => {
    for (const pageStatus of [502, 503, 504]) {
      assert.deepEqual((await run({ pageStatus })).lines, failed('login', 'service_unavailable'))
    }
    assert.deepEqual((await run({ pageStatus: 500 })).lines, failed('login', 'navigation_failed'))
    assert.deepEqual((await run({ away: true })).lines, failed('login', 'host_unreachable'))
  })

  it('open_conversations and check_filters pass on the two chats with AI, gone under Mine and back under All', async () => {
    const { code, lines, logins, opened } = await run({ page: inbox(), steps: LIST_STEPS })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversations ok',
      'ACCEPTANCE_STEP: check_filters ok',
      'ACCEPTANCE_VERDICT: PASS',
    ])
    assert.equal(code, 0)
    assert.equal(logins.length, 1)
    // Both by the sign-in: one more, right after it, would cut off the Worker's screenshot of that step.
    assert.equal(opened, 2)
  })

  it('open_conversations opens the page once more when the list does not show', async () => {
    const page = (time) => (time < 3 ? HOME : inbox())
    const { lines, opened } = await run({ page, steps: ['login', 'open_conversations'] })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversations ok',
      'ACCEPTANCE_VERDICT: PASS',
    ])
    assert.equal(opened, 3)
  })

  it('open_conversations fails when the list never shows', async () => {
    const { lines } = await run({ steps: ['login', 'open_conversations'] })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_conversations', 'assertion_failed')])
  })

  it('open_conversations fails when one of the two chats is not with AI', async () => {
    const all = `<ul>${row('ZZ.ACCEPT0001', 'With AI')}${row('ZZ.ACCEPT0002', 'With you')}</ul>`
    const { lines } = await run({ page: inbox({ all }), steps: LIST_STEPS })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_conversations', 'assertion_failed')])
  })

  it('open_conversation opens ZZ.ACCEPT0002 and finds its six messages in order, the list gone from sight', async () => {
    const { code, lines, logins, opened } = await run({ page: inbox(), steps: [...LIST_STEPS, 'open_conversation'] })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversations ok',
      'ACCEPTANCE_STEP: check_filters ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      'ACCEPTANCE_VERDICT: PASS',
    ])
    assert.equal(code, 0)
    assert.equal(logins.length, 1)
    assert.equal(opened, 2)
  })

  it('open_conversation right after the sign-in passes too', async () => {
    const { lines } = await run({ page: inbox(), steps: ['login', 'open_conversation'] })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', 'ACCEPTANCE_STEP: open_conversation ok', 'ACCEPTANCE_VERDICT: PASS'])
  })

  it('open_conversation fails when one of the six messages is missing', async () => {
    const { lines } = await run({ page: inbox({ chat: said(MESSAGES.slice(0, 5)) }), steps: ['login', 'open_conversation'] })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_conversation', 'assertion_failed')])
  })

  it('open_conversation fails when the messages are out of order', async () => {
    const swapped = [MESSAGES[1], MESSAGES[0], ...MESSAGES.slice(2)]
    const { lines } = await run({ page: inbox({ chat: said(swapped) }), steps: ['login', 'open_conversation'] })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_conversation', 'assertion_failed')])
  })

  it('open_conversation fails when a message is in the page but not laid out', async () => {
    const chat = said(MESSAGES).replace(`<p>${MESSAGES[5]}</p>`, `<p hidden>${MESSAGES[5]}</p>`)
    const { lines } = await run({ page: inbox({ chat }), steps: ['login', 'open_conversation'] })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_conversation', 'assertion_failed')])
  })

  it('open_conversation looks for the seed’s second conversation, letter for letter', () => {
    assert.equal(MESSAGES.length, 6)
    assert.deepEqual(seeded(), MESSAGES)
  })

  it('check_follows passes once the chat opened has had two answers to the changes, its six messages there', async () => {
    const steps = [...LIST_STEPS, 'open_conversation', 'check_follows']
    const { code, lines, logins, opened, changes } = await run({ page: inbox(), steps })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversations ok',
      'ACCEPTANCE_STEP: check_filters ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      'ACCEPTANCE_STEP: check_follows ok',
      'ACCEPTANCE_VERDICT: PASS',
    ])
    assert.equal(code, 0)
    assert.equal(logins.length, 1)
    assert.equal(opened, 2)
    assert.ok(changes >= 2)
  })

  it('check_follows fails when the changes are answered 503', async () => {
    const steps = ['login', 'open_conversation', 'check_follows']
    const { lines, changes } = await run({ page: inbox(), steps, changesStatus: 503 })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_follows', 'assertion_failed'),
    ])
    assert.ok(changes >= 2)
  })

  it('check_follows fails when the page says the connection is lost', async () => {
    const { lines } = await run({ page: inbox({ lost: true }), steps: ['login', 'open_conversation', 'check_follows'] })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_follows', 'assertion_failed'),
    ])
  })

  it('check_follows fails when a message is gone once the changes are answered', async () => {
    const { lines } = await run({ page: inbox({ forget: true }), steps: ['login', 'open_conversation', 'check_follows'] })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_follows', 'assertion_failed'),
    ])
  })

  const REPLY_STEPS = ['login', 'open_conversation', 'check_reply_closed']

  it('check_reply_closed passes on the chat opened, its reply box there and disabled, and no Send to press', async () => {
    const { code, lines, logins } = await run({ page: inbox(), steps: REPLY_STEPS })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      'ACCEPTANCE_STEP: check_reply_closed ok',
      'ACCEPTANCE_VERDICT: PASS',
    ])
    assert.equal(code, 0)
    assert.equal(logins.length, 1)
  })

  it('check_reply_closed fails when the reply box is not disabled', async () => {
    const chat = said(MESSAGES, '<textarea aria-label="Write a reply…" placeholder="Write a reply…"></textarea>')
    const { lines } = await run({ page: inbox({ chat }), steps: REPLY_STEPS })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_reply_closed', 'assertion_failed'),
    ])
  })

  it('check_reply_closed fails when Send can be pressed, and not when it is off', async () => {
    const pressable = await run({
      page: inbox({ chat: said(MESSAGES, `${CLOSED_BOX}<button type="button">Send</button>`) }),
      steps: REPLY_STEPS,
    })
    assert.deepEqual(pressable.lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_reply_closed', 'assertion_failed'),
    ])
    const off = await run({
      page: inbox({ chat: said(MESSAGES, `${CLOSED_BOX}<button type="button" aria-disabled="true">Send</button>`) }),
      steps: REPLY_STEPS,
    })
    assert.equal(off.lines.at(-1), 'ACCEPTANCE_VERDICT: PASS')
  })

  it('check_reply_closed fails when the chat has no reply box', async () => {
    const { lines } = await run({ page: inbox({ chat: said(MESSAGES, '') }), steps: REPLY_STEPS })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_reply_closed', 'element_missing'),
    ])
  })

  const TEMPLATE_STEPS = ['login', 'open_conversation', 'check_templates']

  it('check_templates passes once Use a template shows No templates yet, and Close takes the dialog away', async () => {
    const { code, lines, logins } = await run({ page: inbox({ chat: said(MESSAGES, templates()) }), steps: TEMPLATE_STEPS })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      'ACCEPTANCE_STEP: check_templates ok',
      'ACCEPTANCE_VERDICT: PASS',
    ])
    assert.equal(code, 0)
    assert.equal(logins.length, 1)
  })

  it('check_templates fails when Close does not take the dialog away', async () => {
    const chat = said(MESSAGES, templates({ closes: false }))
    const { lines } = await run({ page: inbox({ chat }), steps: TEMPLATE_STEPS })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_templates', 'assertion_failed'),
    ])
  })

  it('check_templates fails when the dialog does not say No templates yet', async () => {
    const chat = said(MESSAGES, templates({ words: 'We couldn’t load the templates' }))
    const { lines } = await run({ page: inbox({ chat }), steps: TEMPLATE_STEPS })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_templates', 'assertion_failed'),
    ])
  })

  it('check_templates fails when the chat has no Use a template', async () => {
    const { lines } = await run({ page: inbox(), steps: TEMPLATE_STEPS })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversation ok',
      ...failed('check_templates', 'element_missing'),
    ])
  })

  it('check_unassigned passes once the changes have been answered twice, and no button says what assignment would', async () => {
    // Words near the six, which are not them, pass too.
    const drawn = '<p>Go online</p><button type="button">Queues</button><button type="button">Assign this chat</button>'
    const steps = ['login', 'open_conversations', 'check_unassigned']
    const { code, lines, logins, changes } = await run({ page: inbox({ drawn }), steps })
    assert.deepEqual(lines, [
      'ACCEPTANCE_STEP: login ok',
      'ACCEPTANCE_STEP: open_conversations ok',
      'ACCEPTANCE_STEP: check_unassigned ok',
      'ACCEPTANCE_VERDICT: PASS',
    ])
    assert.equal(code, 0)
    assert.equal(logins.length, 1)
    assert.ok(changes >= 2)
  })

  it('check_unassigned fails on a button that says any of the six, a button element or a role, laid out or not', async () => {
    assert.equal(ASSIGNING.length, 6)
    for (const [index, words] of ASSIGNING.entries()) {
      const drawn =
        index % 2 === 0 ? `<button type="button"> ${words} </button>` : `<span role="button" hidden>${words}</span>`
      const { lines, changes } = await run({ page: inbox({ drawn }), steps: ['login', 'check_unassigned'] })
      assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('check_unassigned', 'assertion_failed')], words)
      assert.ok(changes >= 2)
    }
  })

  it('check_unassigned fails when the changes are answered 503', async () => {
    const { lines, changes } = await run({ page: inbox(), steps: ['login', 'check_unassigned'], changesStatus: 503 })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('check_unassigned', 'assertion_failed')])
    assert.ok(changes >= 2)
  })

  const NOTICE_STEPS = ['login', 'open_notices']

  it('open_notices passes once Alerts shows You’re all caught up, and Close takes the dialog away', async () => {
    const { code, lines, logins, opened } = await run({ page: alerts(), steps: NOTICE_STEPS })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', 'ACCEPTANCE_STEP: open_notices ok', 'ACCEPTANCE_VERDICT: PASS'])
    assert.equal(code, 0)
    assert.equal(logins.length, 1)
    assert.equal(opened, 2)
  })

  it('open_notices fails when Close does not take the dialog away', async () => {
    const { lines } = await run({ page: alerts({ closes: false }), steps: NOTICE_STEPS })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_notices', 'assertion_failed')])
  })

  it('open_notices fails when the alerts do not say You’re all caught up', async () => {
    const { lines } = await run({ page: alerts({ words: 'We couldn’t load your alerts' }), steps: NOTICE_STEPS })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_notices', 'assertion_failed')])
  })

  it('open_notices presses only a button named exactly Alerts', async () => {
    const { lines } = await run({ page: alerts({ bell: 'Alerts, 1 unread' }), steps: NOTICE_STEPS })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_notices', 'element_missing')])
  })

  const SETTINGS_STEPS = ['login', 'check_no_settings']
  const SETTINGS_PASS = ['ACCEPTANCE_STEP: login ok', 'ACCEPTANCE_STEP: check_no_settings ok', 'ACCEPTANCE_VERDICT: PASS']
  // Words near Settings, which are not it, or not on a button, pass too.
  const NEAR = `<button type="button">Inbox</button><p>${SETTINGS}</p><button type="button">${SETTINGS} page</button>`

  it('check_no_settings passes on a wide header with no Settings, once the changes have been answered twice', async () => {
    const { code, lines, logins, changes } = await run({ page: colleague({ header: NEAR }), steps: SETTINGS_STEPS })
    assert.deepEqual(lines, SETTINGS_PASS)
    assert.equal(code, 0)
    assert.equal(logins.length, 1)
    assert.ok(changes >= 2)
  })

  it('check_no_settings passes on a narrow page whose account menu has no Settings, and Close takes it away', async () => {
    const { code, lines, changes } = await run({ page: colleague({ narrow: true, menu: NEAR }), steps: SETTINGS_STEPS })
    assert.deepEqual(lines, SETTINGS_PASS)
    assert.equal(code, 0)
    assert.ok(changes >= 2)
  })

  it('check_no_settings fails on Settings in the header, a button element or a role, laid out or not', async () => {
    for (const header of [
      `<button type="button"> ${SETTINGS} </button>`,
      `<span role="button" hidden>${SETTINGS}</span>`,
    ]) {
      const { lines } = await run({ page: colleague({ header }), steps: SETTINGS_STEPS })
      assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('check_no_settings', 'assertion_failed')], header)
    }
  })

  it('check_no_settings fails on Settings in the account menu, which is on the page only while open', async () => {
    const page = colleague({ narrow: true, menu: `<button type="button">${SETTINGS}</button>` })
    const { lines } = await run({ page, steps: SETTINGS_STEPS })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('check_no_settings', 'assertion_failed')])
  })

  it('check_no_settings fails when Close does not take the account menu away', async () => {
    const { lines } = await run({ page: colleague({ narrow: true, closes: false }), steps: SETTINGS_STEPS })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('check_no_settings', 'assertion_failed')])
  })

  it('check_no_settings fails when the changes are answered 503', async () => {
    const { lines, changes } = await run({ page: colleague(), steps: SETTINGS_STEPS, changesStatus: 503 })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('check_no_settings', 'assertion_failed')])
    assert.ok(changes >= 2)
  })

  it('check_filters fails when Mine still shows the two chats', async () => {
    const { lines } = await run({ page: inbox({ mine: CHATS }), steps: ['login', 'check_filters'] })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('check_filters', 'assertion_failed')])
  })

  it('a step it does not know fails under its own name, after the ones before it', async () => {
    const { lines } = await run({ steps: ['login', 'open_moon'] })
    assert.deepEqual(lines, ['ACCEPTANCE_STEP: login ok', ...failed('open_moon', 'assertion_failed')])
  })

  it('input that is not the contract is refused, and none of it printed', async () => {
    const given = { steps: ['login'], writes: false, attempt: 1, cdp: 'ws://127.0.0.1:1/', hosts: [HOST] }
    for (const line of [
      'not json',
      JSON.stringify(given),
      JSON.stringify({ ...given, credentials: { ...ACCOUNT, password: '' } }),
      JSON.stringify({ ...given, credentials: ACCOUNT, writes: true }),
      JSON.stringify({ ...given, credentials: ACCOUNT, hosts: ['https://workbench.test/'] }),
      JSON.stringify({ ...given, credentials: ACCOUNT, cdp: 'ws://example.com/' }),
    ]) {
      assert.deepEqual((await run({ line })).lines, failed('login', 'login_failed'))
    }
  })

  // The Worker cannot enforce these: it runs the script with the network and the files open to it.
  it('uses only Node, names no host, and has none of what the contract forbids', () => {
    const folder = new URL('.', import.meta.url)
    const sources = readdirSync(folder, { recursive: true })
      .map((name) => name.replaceAll('\\', '/'))
      .filter((name) => name === 'workbench.mjs' || /^(lib|steps)\/.+\.mjs$/.test(name))
    assert.ok(sources.length >= 5)
    const forbidden =
      /\bFetch\.|captureScreenshot|createTarget|createBrowserContext|[gs]etCookies|\bfetch\(|\bimport\(|\brequire\(|console\.|stderr|acuventech/
    for (const name of sources) {
      const source = readFileSync(new URL(name, folder), 'utf8')
      for (const [, from] of source.matchAll(/\bfrom '([^']+)'/g)) {
        assert.match(from, /^(\.{1,2}\/|node:(process|timers\/promises)$)/, `${name} imports ${from}`)
      }
      assert.doesNotMatch(source, forbidden, name)
    }
  })
})

// The acceptance script, unchanged, in a real browser, against a made-up workbench:
//
//   node --test scripts/acceptance/workbench.test.mjs
//
// Needs Chrome and openssl. The made-up page follows what CHAT-TASK-092 and 104 fix
// about the real one; that the real one is like that is only known from a run
// against the Demo (local.mjs).
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs'
import { createServer } from 'node:https'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import process from 'node:process'
import { after, before, describe, it } from 'node:test'
import { runOnce } from './local.mjs'

const CHROME = [
  process.env.CHROME_PATH,
  '/usr/bin/google-chrome',
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
].find((path) => path && existsSync(path))

const HOST = 'workbench.test'
const ACCOUNT = { tenant: 'made-up-tenant', username: 'made.up', password: 'a "made-up" pässword\\' }

/** The page: signs in as the real one does, then shows what `signedIn(username)` gives. */
const workbench = (signedIn) => `<!doctype html><title>made up</title>
<div id="root"><form>
  <input autocomplete="organization"><input autocomplete="username">
  <input type="password" autocomplete="current-password"><button type="submit">Sign in</button>
</form></div>
<script>
  document.querySelector('form').addEventListener('submit', async (event) => {
    event.preventDefault()
    const [tenant, username, password] = [...document.querySelectorAll('input')].map((field) => field.value)
    const answer = await fetch('/api/workbench/session', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tenant, username, password }),
    })
    if (answer.ok) document.querySelector('#root').innerHTML = (${signedIn})(username)
  })
</script>`

const HOME = workbench((username) => `<header><span title="${username}">${username}</span></header><h1>Inbox</h1>`)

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

/** One run against a made-up workbench: what the script printed, and the logins the page sent. */
async function run({ page = HOME, pageStatus = 200, loginStatus = 200, steps = ['login'], away = false, line } = {}) {
  const logins = []
  const server = createServer(tls, async (request, response) => {
    if (request.method === 'POST' && request.url === '/api/workbench/session') {
      let body = ''
      for await (const chunk of request) body += chunk
      logins.push(JSON.parse(body))
      response.writeHead(loginStatus, { 'Content-Type': 'application/json' }).end('{}')
    } else if (request.url === '/workbench') {
      response.writeHead(pageStatus, { 'Content-Type': 'text/html; charset=utf-8' }).end(page)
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
    const { code, output } = await runOnce({
      chrome: CHROME,
      host: HOST,
      steps,
      credentials: ACCOUNT,
      browserArgs: [`--host-resolver-rules=MAP ${HOST}:443 127.0.0.1:${port}`, '--ignore-certificate-errors'],
      line,
    })
    return { code, lines: output.trimEnd().split('\n'), logins }
  } finally {
    if (!away) await stop()
  }
}

const failed = (step, code) => [`ACCEPTANCE_VERDICT: FAIL ${step} ${code}`]

// Side by side: three of these wait out the script's own 30 seconds.
describe('the acceptance script', { concurrency: 4 }, () => {
  it('a workbench that is switched off, or a blank page, has no form', async () => {
    const { lines, logins } = await run({ page: '<!doctype html><h1>Nothing to sign in to yet</h1>' })
    assert.deepEqual(lines, failed('login', 'element_missing'))
    assert.deepEqual(logins, [])
  })

  it('somebody else signed in is not a pass', async () => {
    const page = workbench(() => '<span>somebody.else</span>')
    assert.deepEqual((await run({ page })).lines, failed('login', 'assertion_failed'))
  })

  it('a username that is in the page but hidden is not a pass', async () => {
    const page = workbench((username) => `<span style="display: none">${username}</span>`)
    assert.deepEqual((await run({ page })).lines, failed('login', 'assertion_failed'))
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
    assert.deepEqual((await run({ page: before })).lines, failed('login', 'page_error'))
    assert.deepEqual((await run({ page: after })).lines, failed('login', 'page_error'))
  })

  it('tells a server that is away from one that answers wrongly', async () => {
    assert.deepEqual((await run({ pageStatus: 503 })).lines, failed('login', 'service_unavailable'))
    assert.deepEqual((await run({ pageStatus: 500 })).lines, failed('login', 'navigation_failed'))
    assert.deepEqual((await run({ away: true })).lines, failed('login', 'host_unreachable'))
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
      /\bFetch\.|captureScreenshot|createTarget|createBrowserContext|[gs]etCookies|\bfetch\(|\bimport\(|\brequire\(|console\.|acuventech/
    for (const name of sources) {
      const source = readFileSync(new URL(name, folder), 'utf8')
      for (const [, from] of source.matchAll(/\bfrom '([^']+)'/g)) {
        assert.match(from, /^(\.{1,2}\/|node:(process|timers\/promises)$)/, `${name} imports ${from}`)
      }
      assert.doesNotMatch(source, forbidden, name)
    }
  })
})

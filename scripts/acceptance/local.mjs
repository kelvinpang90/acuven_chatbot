// Run the acceptance script from this machine, the way the Worker does: start a
// browser, hand the script one line on stdin, show the lines it prints.
//
//   node scripts/acceptance/local.mjs <chrome> <host> [screenshot.png]
//
// It asks for the account. The password is not shown, stored or passed as an argument.
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import process from 'node:process'
import { createInterface } from 'node:readline/promises'
import { setTimeout as sleep } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { Cdp } from './lib/cdp.mjs'
import { HOST } from './lib/protocol.mjs'

const SCRIPT = fileURLToPath(new URL('./workbench.mjs', import.meta.url))
const BROWSER_START_MS = 30_000

/**
 * Run the script once. Gives its exit code (null when it was interrupted), what it printed on
 * stdout and on stderr, and the browser's profile folder, by then deleted.
 * `screenshot` is a file for the page as the script left it; `line` replaces the whole input (tests).
 */
export async function runOnce({ chrome, host, steps, credentials, browserArgs, screenshot, line }) {
  const profile = mkdtempSync(join(tmpdir(), 'acceptance-'))
  const browser = spawn(
    chrome,
    [
      '--headless=new',
      `--user-data-dir=${profile}`,
      '--remote-debugging-port=0',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-background-networking',
      '--disable-component-update',
      '--disable-sync',
      '--disable-extensions',
      '--disable-quic',
      ...browserArgs,
      'about:blank',
    ],
    { stdio: 'ignore' },
  )
  const gone = new Promise((resolve) => {
    browser.once('exit', resolve)
    browser.once('error', resolve)
  })
  // Ctrl+C ends the two of them, and then this goes the usual way: the profile holds the session's cookie.
  let script
  const interrupt = () => {
    script?.kill()
    browser.kill()
  }
  process.on('SIGINT', interrupt)
  try {
    const cdp = await debuggingAddress(profile, browser)
    script = spawn(process.execPath, [SCRIPT], { stdio: ['pipe', 'pipe', 'pipe'] })
    let output = ''
    let errors = ''
    script.stdout.setEncoding('utf8').on('data', (chunk) => (output += chunk))
    script.stderr.setEncoding('utf8').on('data', (chunk) => (errors += chunk))
    const ended = new Promise((resolve) => script.once('close', resolve))
    const input = { steps, writes: false, attempt: 1, cdp, hosts: [host], credentials }
    script.stdin.end(`${line ?? JSON.stringify(input)}\n`)
    const code = await ended
    if (screenshot) await savePage(cdp, screenshot).catch(() => console.error('the screenshot could not be saved'))
    return { code, output, errors, profile }
  } finally {
    browser.kill()
    await gone
    await removeProfile(profile)
    process.off('SIGINT', interrupt)
  }
}

/** The browser's helpers hold the profile, and write to it, for a moment after it has gone. */
async function removeProfile(profile) {
  for (let tries = 0; tries < 40; tries += 1) {
    // From the top each time: what is left may be new. rm's own retries do not look again.
    await rm(profile, { recursive: true, force: true }).catch(() => {})
    if (!existsSync(profile)) return
    await sleep(250)
  }
  // Said, not thrown: the verdict matters more.
  console.error(`delete this folder by hand, it may hold a session: ${profile}`)
}

async function debuggingAddress(profile, browser) {
  const file = join(profile, 'DevToolsActivePort')
  for (const end = Date.now() + BROWSER_START_MS; Date.now() < end; await sleep(50)) {
    if (browser.exitCode !== null || browser.signalCode !== null) break
    if (!existsSync(file)) continue
    const [port, path] = readFileSync(file, 'utf8').split('\n')
    if (path) return `ws://127.0.0.1:${port}${path.trim()}`
  }
  throw new Error('the browser did not start')
}

async function savePage(url, file) {
  const cdp = await Cdp.connect(url)
  const { targetInfos } = await cdp.send('Target.getTargets')
  const { targetId } = targetInfos.find((target) => target.type === 'page')
  const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten: true })
  const { data } = await cdp.send('Page.captureScreenshot', {}, sessionId)
  writeFileSync(file, Buffer.from(data, 'base64'))
  cdp.close()
}

async function ask(question) {
  const prompt = createInterface({ input: process.stdin, output: process.stdout })
  const answer = await prompt.question(question)
  prompt.close()
  return answer
}

/** Ask without showing what is typed or pasted. */
function askHidden(question) {
  process.stdout.write(question)
  process.stdin.setRawMode(true)
  process.stdin.setEncoding('utf8')
  process.stdin.resume()
  return new Promise((resolve) => {
    const typed = []
    const onData = (chunk) => {
      // An arrow or another such key, which arrives as one piece.
      if (chunk.startsWith('\u001b')) return
      for (const char of chunk) {
        if (char === '\u0003') process.exit(130)
        if (char === '\r' || char === '\n') {
          process.stdin.off('data', onData)
          process.stdin.setRawMode(false)
          process.stdin.pause()
          process.stdout.write('\n')
          resolve(typed.join(''))
          return
        }
        if (char === '\b' || char === '\u007f') typed.pop()
        else typed.push(char)
      }
    }
    process.stdin.on('data', onData)
  })
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [chrome, host, screenshot] = process.argv.slice(2)
  if (!chrome || !HOST.test(host ?? '') || !process.stdin.isTTY) {
    console.error('usage, in a terminal: node scripts/acceptance/local.mjs <chrome> <host name alone> [screenshot.png]')
    process.exit(2)
  }
  const credentials = {
    tenant: await ask('Company ID: '),
    username: await ask('Username: '),
    password: await askHidden('Password (not shown): '),
  }
  // The browser reaches the one host and nothing else, as it does under the Worker.
  const browserArgs = [`--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE ${host}`]
  const { code, output, errors } = await runOnce({ chrome, host, steps: ['login'], credentials, browserArgs, screenshot })
  process.stdout.write(output)
  process.stderr.write(errors)
  if (code === null) console.error('interrupted: there is no verdict')
  process.exitCode = code ?? 1
}

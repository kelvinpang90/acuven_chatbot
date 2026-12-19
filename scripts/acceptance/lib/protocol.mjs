// What the Worker hands the script, and the only lines the script may print
// (control plane: docs/ONBOARD-PROJECT.md, the browser acceptance contract).
// Nothing received is ever printed back, and no error text either.
import process from 'node:process'

const INPUT_TIMEOUT_MS = 10_000
const INPUT_MAX_CHARS = 64 * 1024

const STEP = /^[a-z][a-z0-9_]{1,31}$/
export const HOST = /^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$/
const CREDENTIALS = ['tenant', 'username', 'password']

/** A step that failed, as one of the contract's codes. It carries no message, so none can be printed. */
export class StepFailure extends Error {
  constructor(code) {
    super('')
    this.code = code
  }
}

export const fail = (code) => new StepFailure(code)

/** The first line of stdin; '' when none arrives in time or it is too long. */
export function readInput() {
  return new Promise((resolve) => {
    let text = ''
    const done = (line) => {
      clearTimeout(timer)
      process.stdin.destroy()
      resolve(line)
    }
    const timer = setTimeout(() => done(''), INPUT_TIMEOUT_MS)
    process.stdin.setEncoding('utf8')
    process.stdin.on('data', (chunk) => {
      text += chunk
      const end = text.indexOf('\n')
      if (end >= 0) done(text.slice(0, end))
      else if (text.length > INPUT_MAX_CHARS) done('')
    })
    process.stdin.on('end', () => done(text))
    process.stdin.on('error', () => done(''))
  })
}

const isText = (value) => typeof value === 'string' && value !== ''
const isListOf = (value, pattern) =>
  Array.isArray(value) && value.length > 0 && value.every((item) => typeof item === 'string' && pattern.test(item))

/** The input, checked; `input` is null when any of it is not as the contract says. */
export function parseInput(line) {
  let given
  try {
    given = JSON.parse(line)
  } catch {
    given = null
  }
  const steps = isListOf(given?.steps, STEP) ? given.steps : null
  const firstStep = steps?.[0] ?? 'login'
  const valid =
    steps !== null &&
    // Every step here only reads, so a task that asks for writes asks for something else.
    given.writes === false &&
    isText(given.cdp) &&
    /^ws:\/\/127\.0\.0\.1:\d+\//.test(given.cdp) &&
    isListOf(given.hosts, HOST) &&
    CREDENTIALS.every((name) => isText(given.credentials?.[name]))
  if (!valid) return { firstStep, input: null }
  const { tenant, username, password } = given.credentials
  return { firstStep, input: { steps, cdp: given.cdp, host: given.hosts[0], tenant, username, password } }
}

export function reportStep(step) {
  process.stdout.write(`ACCEPTANCE_STEP: ${step} ok\n`)
}

let finished = false

/** Print the verdict, once, and exit. `failure` is null for a pass, else { step, code }. */
export function finish(failure) {
  if (finished) return
  finished = true
  const verdict = failure === null ? 'PASS' : `FAIL ${failure.step} ${failure.code}`
  process.stdout.write(`ACCEPTANCE_VERDICT: ${verdict}\n`, () => process.exit(failure === null ? 0 : 1))
}

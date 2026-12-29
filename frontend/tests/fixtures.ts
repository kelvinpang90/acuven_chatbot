import { test as base, expect, type Request } from '@playwright/test'
import { WORKBENCH_SESSION } from './data'

export { expect }

/**
 * One answer: JSON, a body that is not JSON, a status with no body at all (a
 * 204), or no answer at all, as when the network is down. Since CHAT-TASK-150
 * also a file: its bytes, of `type`, with `headers` besides; a 200 asked for a
 * Range is answered 206 with that part, as the backend does, or 416 when the
 * range starts past the end, an empty file's included.
 */
export type Reply =
  | { status: number; body: object }
  | { status: number; text: string }
  | { status: number; empty: true }
  | FileReply
  | { offline: true }

export type FileReply = { status: number; bytes: Uint8Array | string; type: string; headers?: Record<string, string> }

/**
 * What the fake backend answers: a body for 200, or a function that picks the
 * reply. The function may return a promise, which holds the answer back until it
 * settles.
 */
type Answer = object | ((request: Request) => Reply | Promise<Reply>)

/** One request a page made to the backend. */
export interface Call {
  method: string
  path: string
  query: Record<string, string>
  headers: Record<string, string>
  body: unknown
}

/** The token the fake backend takes. The real one is the server's; this is only text. */
export const TOKEN = 'made-up'

/** The backend, made up. Anything a test has not named an answer for fails it. */
export class FakeBackend {
  readonly calls: Call[] = []
  private readonly answers = new Map<string, Answer>()

  /**
   * The anti-forgery token the workbench's session stands for. A request that
   * changes something there, the login aside, without it in X-CSRF-Token is
   * answered 403 csrf_failed, as the real one is. A test that swaps the session
   * swaps this too.
   */
  csrfToken: string = WORKBENCH_SESSION.csrf_token

  on(method: string, path: string, answer: Answer): void {
    this.answers.set(`${method} ${path}`, answer)
  }

  find(method: string, path: string): Answer | undefined {
    return this.answers.get(`${method} ${path}`)
  }

  /** The bodies of the requests made so far to one endpoint, oldest first. */
  sent(method: string, path: string): unknown[] {
    return this.calls.filter((call) => call.method === method && call.path === path).map((call) => call.body)
  }
}

// What the frontend's nginx hands to the backend (nginx.conf). `/console` itself
// is a page, so only what is below it counts.
const BACKEND = /^\/(api|console|webhook)\//

// What a page asks for itself, as opposed to the scripts and styles it is made of.
const ASKED_BY_CODE = ['fetch', 'xhr', 'eventsource']

// The one endpoint the pages read without a token.
const PUBLIC = '/api/bots'

// The workbench signs people in itself (CHAT-TASK-092): its endpoints take no
// console token, and a page that sends one there has leaked it.
const WORKBENCH = '/api/workbench/'

// The login and the change of password, which take JSON only and answer
// anything else with 415 (check_media_type in backend/app/routers/workbench.py).
// The change of password checks the anti-forgery header first, as its
// dependency does there; the login has none to check.
const WORKBENCH_LOGIN = '/api/workbench/session'
const WORKBENCH_PASSWORD = '/api/workbench/password'
// Since CHAT-TASK-127 the login with the CRM's token, which has no anti-forgery header to check either.
const WORKBENCH_CRM_LOGIN = '/api/workbench/session/crm'
const LOGINS = [WORKBENCH_LOGIN, WORKBENCH_CRM_LOGIN]
const TAKES_JSON = [WORKBENCH_LOGIN, WORKBENCH_PASSWORD, WORKBENCH_CRM_LOGIN]
// A reply to a conversation (backend/app/routers/workbench_actions.py) takes JSON only too, and so,
// since CHAT-TASK-112, does a template sent in one, and since CHAT-TASK-116 a transfer and an assignment.
const WORKBENCH_REPLY = /^\/api\/workbench\/conversations\/[^/]+\/(reply|template|transfer|assign)$/
// Going online or away (backend/app/routers/workbench_desk.py) too, since CHAT-TASK-113; and,
// since CHAT-TASK-121, every PUT and PATCH of the workbench, the supervisor's settings among them.
const TAKES_JSON_ALWAYS = ['PUT', 'PATCH']
// Since CHAT-TASK-122 a group created (backend/app/routers/workbench_manage.py), and since CHAT-TASK-124 a category.
const WORKBENCH_CREATED = ['/api/workbench/groups', '/api/workbench/categories']

// What reads and does not change anything.
const READS = ['GET', 'HEAD', 'OPTIONS']

function mediaType(headers: Record<string, string>): string {
  return (headers['content-type'] ?? '').split(';', 1)[0].trim().toLowerCase()
}

// One range of bytes, as a browser asks for it: `bytes=0-0`, `bytes=100-`, `bytes=-500`.
const RANGE = /^bytes=(\d*)-(\d*)$/

/**
 * A file's answer: the whole of it, or with a Range the part asked for, 206,
 * with Content-Range and Accept-Ranges, without which a browser cannot seek in
 * a sound; 416 for a range that starts past the end. Not a 200, it is as it is.
 */
function fileAnswer(reply: FileReply, range: string | undefined) {
  const whole = typeof reply.bytes === 'string' ? Buffer.from(reply.bytes, 'utf8') : Buffer.from(reply.bytes)
  const headers = { 'Accept-Ranges': 'bytes', ...reply.headers }
  const asked = range === undefined || reply.status !== 200 ? null : RANGE.exec(range.trim())
  if (asked === null || (asked[1] === '' && asked[2] === '')) {
    return { status: reply.status, contentType: reply.type, headers, body: whole }
  }
  const total = whole.length
  let start: number
  let end: number
  if (asked[1] === '') {
    start = Math.max(0, total - Number(asked[2]))
    end = total - 1
  } else {
    start = Number(asked[1])
    end = asked[2] === '' ? total - 1 : Math.min(Number(asked[2]), total - 1)
  }
  if (start >= total || end < start) {
    return { status: 416, contentType: reply.type, headers: { ...headers, 'Content-Range': `bytes */${total}` }, body: '' }
  }
  return {
    status: 206,
    contentType: reply.type,
    headers: { ...headers, 'Content-Range': `bytes ${start}-${end}/${total}` },
    body: whole.subarray(start, end + 1),
  }
}

// Chrome's own line for a 4xx or 5xx. The tests that answer with one mean to.
const FAILED_LOAD = 'Failed to load resource'

/**
 * Every test gets a fake backend, which answers 401 without the token, as the real
 * one does. The test fails if the page threw, logged an error, asked the backend for
 * something the test did not name, or left this machine.
 */
export const test = base.extend<{ backend: FakeBackend }>({
  backend: [
    async ({ context, baseURL }, use) => {
      const backend = new FakeBackend()
      const problems: string[] = []

      // On the context, not the page, so a window a page opens is covered too.
      context.on('weberror', (failure) => problems.push(`the page threw: ${failure.error().message}`))
      context.on('console', (message) => {
        if (message.type() === 'error' && !message.text().startsWith(FAILED_LOAD)) {
          problems.push(`the page logged: ${message.text()}`)
        }
      })

      await context.route('**/*', async (route) => {
        const request = route.request()
        const url = new URL(request.url())
        if (url.origin !== baseURL) {
          problems.push(`a request left this machine: ${url.origin}`)
          return route.abort()
        }
        if (!BACKEND.test(url.pathname)) {
          // A misspelt path: the preview server, like nginx, answers it with index.html.
          if (ASKED_BY_CODE.includes(request.resourceType())) {
            problems.push(`not a backend path: ${request.method()} ${url.pathname}`)
          }
          return route.continue()
        }

        const headers = await request.allHeaders()
        backend.calls.push({
          method: request.method(),
          path: url.pathname,
          query: Object.fromEntries(url.searchParams),
          headers,
          body: request.postDataJSON(),
        })
        const stream = url.pathname === '/console/stream'
        // EventSource cannot set a header, so the feed's token is in its address.
        const token = stream ? url.searchParams.get('token') : request.headers()['x-console-token']
        if (url.pathname.startsWith(WORKBENCH)) {
          if (headers['x-console-token'] !== undefined) {
            problems.push(`the console token went to ${request.method()} ${url.pathname}`)
          }
          const login = request.method() === 'POST' && LOGINS.includes(url.pathname)
          if (!login && !READS.includes(request.method()) && headers['x-csrf-token'] !== backend.csrfToken) {
            return route.fulfill({ status: 403, json: { detail: 'csrf_failed' } })
          }
          const takesJson =
            (request.method() === 'POST' &&
              (TAKES_JSON.includes(url.pathname) || WORKBENCH_REPLY.test(url.pathname) || WORKBENCH_CREATED.includes(url.pathname))) ||
            TAKES_JSON_ALWAYS.includes(request.method())
          if (takesJson && mediaType(headers) !== 'application/json') {
            return route.fulfill({ status: 415, json: { detail: 'unsupported_media_type' } })
          }
        } else if (token !== TOKEN && url.pathname !== PUBLIC) {
          return route.fulfill({ status: 401, json: { detail: 'wrong token' } })
        }
        // The live feed: open, and silent. `retry` keeps the browser from asking
        // again during the test once this answer ends.
        if (stream) {
          return route.fulfill({
            contentType: 'text/event-stream',
            body: 'retry: 600000\nevent: hello\ndata: {"boot_id":"test"}\n\n',
          })
        }
        const answer = backend.find(request.method(), url.pathname)
        if (answer === undefined) {
          problems.push(`no answer for ${request.method()} ${url.pathname}`)
          return route.fulfill({ status: 404, json: {} })
        }
        const reply: Reply = typeof answer === 'function' ? await answer(request) : { status: 200, body: answer }
        if ('offline' in reply) return route.abort('internetdisconnected')
        if ('text' in reply) return route.fulfill({ status: reply.status, contentType: 'text/html', body: reply.text })
        if ('empty' in reply) return route.fulfill({ status: reply.status, body: '' })
        if ('bytes' in reply) return route.fulfill(fileAnswer(reply, headers['range']))
        return route.fulfill({ status: reply.status, json: reply.body })
      })

      await use(backend)
      expect(problems).toEqual([])
    },
    { auto: true },
  ],
})

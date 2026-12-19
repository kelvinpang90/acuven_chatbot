import { test as base, expect, type Request } from '@playwright/test'

export { expect }

/** One answer: JSON, a body that is not JSON, or none at all, as when the network is down. */
export type Reply = { status: number; body: object } | { status: number; text: string } | { offline: true }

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

// The login, which takes JSON only and answers anything else with 415
// (check_media_type in backend/app/routers/workbench.py).
const WORKBENCH_LOGIN = '/api/workbench/session'

function mediaType(headers: Record<string, string>): string {
  return (headers['content-type'] ?? '').split(';', 1)[0].trim().toLowerCase()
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
          if (
            request.method() === 'POST' &&
            url.pathname === WORKBENCH_LOGIN &&
            mediaType(headers) !== 'application/json'
          ) {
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
        return route.fulfill({ status: reply.status, json: reply.body })
      })

      await use(backend)
      expect(problems).toEqual([])
    },
    { auto: true },
  ],
})

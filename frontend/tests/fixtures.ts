import { test as base, expect, type Request } from '@playwright/test'

export { expect }

/** What the fake backend answers: a body for 200, or a function that picks both. */
type Answer = object | ((request: Request) => { status: number; body: object })

/** One request a page made to the backend. */
export interface Call {
  method: string
  path: string
  token: string | undefined
  body: unknown
}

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

// Chrome's own line for a 4xx or 5xx. The tests that answer with one mean to.
const FAILED_LOAD = 'Failed to load resource'

/**
 * Every test gets a fake backend, and fails if the page threw, logged an error,
 * asked the backend for something the test did not name, or left this machine.
 */
export const test = base.extend<{ backend: FakeBackend }>({
  backend: [
    async ({ page, baseURL }, use) => {
      const backend = new FakeBackend()
      const problems: string[] = []

      page.on('pageerror', (error) => problems.push(`the page threw: ${error.message}`))
      page.on('console', (message) => {
        if (message.type() === 'error' && !message.text().startsWith(FAILED_LOAD)) {
          problems.push(`the page logged: ${message.text()}`)
        }
      })

      await page.route('**/*', async (route) => {
        const request = route.request()
        const url = new URL(request.url())
        if (url.origin !== baseURL) {
          problems.push(`a request left this machine: ${url.origin}`)
          return route.abort()
        }
        if (!BACKEND.test(url.pathname)) return route.continue()

        backend.calls.push({
          method: request.method(),
          path: url.pathname,
          token: request.headers()['x-console-token'],
          body: request.postDataJSON(),
        })
        // The live feed: open, and silent. `retry` keeps the browser from asking
        // again during the test once this answer ends.
        if (url.pathname === '/console/stream') {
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
        const { status, body } = typeof answer === 'function' ? answer(request) : { status: 200, body: answer }
        return route.fulfill({ status, json: body })
      })

      await use(backend)
      expect(problems).toEqual([])
    },
    { auto: true },
  ],
})

/** The token the pages are opened with. Any text will do: the fake backend decides. */
export const TOKEN = 'made-up'

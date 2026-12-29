// The one page the steps work on. It watches the network but never intercepts,
// changes or answers a request, opens no page of its own and takes no screenshot.
import { setTimeout as sleep } from 'node:timers/promises'
import { Cdp } from './cdp.mjs'
import { fail } from './protocol.mjs'

const POLL_MS = 200
// Longer than the Worker's proxy takes to give up on a host (15 seconds), so that a
// host out of reach is told from a page that failed: only the first is tried again.
const NAVIGATION_LIMIT_MS = 45_000
const DOCUMENT_WAIT_MS = 5_000
// What the proxies in front of the app answer while it is away, e.g. mid-restart.
const AWAY = [502, 503, 504]

export class Page {
  #cdp
  #session
  #host
  /** loaderId of a document -> its HTTP status. */
  #documents = new Map()
  /** requestId -> { method, path, status }, for requests to the host only; no query, header or body. */
  #requests = new Map()
  #threw = false

  /** Take over the blank page the browser starts with. */
  static async adopt(cdpUrl, host) {
    try {
      const cdp = await Cdp.connect(cdpUrl)
      const { targetInfos } = await cdp.send('Target.getTargets')
      const blank = targetInfos.filter((target) => target.type === 'page' && target.url === 'about:blank')
      if (blank.length !== 1) throw fail('navigation_failed')
      const { sessionId } = await cdp.send('Target.attachToTarget', { targetId: blank[0].targetId, flatten: true })
      const page = new Page(cdp, sessionId, host)
      await page.#send('Network.enable')
      await page.#send('Runtime.enable')
      return page
    } catch {
      throw fail('navigation_failed')
    }
  }

  constructor(cdp, session, host) {
    this.#cdp = cdp
    this.#session = session
    this.#host = host
    cdp.onEvent((event) => {
      if (event.sessionId === session) this.#observe(event.method, event.params)
    })
  }

  #send(method, params, limitMs) {
    return this.#cdp.send(method, params, this.#session, limitMs)
  }

  #observe(method, params) {
    if (method === 'Runtime.exceptionThrown') {
      this.#threw = true
    } else if (method === 'Network.requestWillBeSent') {
      const url = new URL(params.request.url)
      if (url.protocol === 'https:' && url.host === this.#host) {
        this.#requests.set(params.requestId, { method: params.request.method, path: url.pathname, status: null })
      }
    } else if (method === 'Network.responseReceived') {
      if (params.type === 'Document') this.#documents.set(params.loaderId, params.response.status)
      const request = this.#requests.get(params.requestId)
      if (request !== undefined) request.status = params.response.status
    }
  }

  /** Open a path of the host, and judge the answer to the document itself. */
  async open(path) {
    let opened
    try {
      opened = await this.#send('Page.navigate', { url: `https://${this.#host}${path}` }, NAVIGATION_LIMIT_MS)
    } catch {
      throw fail('navigation_failed')
    }
    const status = await this.until(() => this.#documents.get(opened.loaderId), DOCUMENT_WAIT_MS)
    if (status === undefined) throw fail(opened.errorText ? 'host_unreachable' : 'navigation_failed')
    if (AWAY.includes(status)) throw fail('service_unavailable')
    if (status !== 200) throw fail('navigation_failed')
    // A redirect may have led elsewhere, and what comes next may be a password.
    if ((await this.run(() => location.host)) !== this.#host) throw fail('navigation_failed')
  }

  /** Poll until `look` gives something other than undefined, null or false; undefined when time is up. */
  async until(look, limitMs) {
    const end = Date.now() + limitMs
    for (;;) {
      const seen = await look()
      if (seen !== undefined && seen !== null && seen !== false) return seen
      if (Date.now() >= end) return undefined
      await sleep(POLL_MS)
    }
  }

  /** Run a function in the page; null when it could not run, e.g. between two documents. */
  async run(func, ...args) {
    const expression = `(${func})(...${JSON.stringify(args)})`
    try {
      const { result, exceptionDetails } = await this.#send('Runtime.evaluate', { expression, returnByValue: true })
      return exceptionDetails === undefined ? (result.value ?? null) : null
    } catch {
      return null
    }
  }

  /** Type into one field, replacing what is in it. The text never goes into code run in the page. */
  async type(selector, text) {
    const focused = await this.run((wanted) => {
      const field = document.querySelector(wanted)
      field?.focus()
      field?.select()
      return field !== null && document.activeElement === field
    }, selector)
    if (focused !== true) throw fail('element_missing')
    try {
      await this.#send('Input.insertText', { text })
    } catch {
      throw fail('page_error')
    }
    // The length alone: a value never comes back here.
    const length = await this.run((wanted) => document.querySelector(wanted)?.value.length, selector)
    if (length !== text.length) throw fail('assertion_failed')
  }

  /** The status of the first answered request of this kind; undefined while there is none. */
  answered(method, path) {
    return [...this.#requests.values()].find((made) => made.method === method && made.path === path && made.status !== null)?.status
  }

  /** How many requests of this kind have been answered with a 2xx so far: the statuses only, never a body. */
  succeeded(method, path) {
    return [...this.#requests.values()].filter(
      (made) => made.method === method && made.path === path && made.status >= 200 && made.status < 300,
    ).length
  }

  /** Fail if any script on the page has thrown. */
  checkNothingThrew() {
    if (this.#threw) throw fail('page_error')
  }
}

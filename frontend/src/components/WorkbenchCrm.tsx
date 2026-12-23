import { WORKBENCH_CRM_TEXT, withName } from '../i18n/workbenchCrm'
import { StatePage, type Look } from './WorkbenchFrame'

// Coming into the workbench from the CRM (CHAT-TASK-127, DESIGN_CRM_LINK.md
// L-7, L-8, 6.2 and section 15, rules 10 to 12): the one-time token the CRM put
// in the address, after `#crm=`, and the cards the page shows on the way in,
// after the boards crm-opening-phone, crm-switch-*, crm-switching-phone,
// crm-link-* and crm-paused-phone, each a card as state-offline is.
//
// The token is taken out of the address before the page asks anything, with
// history.replaceState, so no entry of the history keeps it; any other fragment
// is left as it is. It is kept in memory only. What its claims say is read
// without checking its signature, only to compare `sub` with the CRM user the
// session is bound to and to know which conversation it named: never shown,
// never taken for who anyone is. The server decides everything.

const FRAGMENT = '#crm='

/** The most characters a token may have to be sent at all: CRM_LOGIN_FIELDS in the router. */
export const TOKEN_MAX = 4096

/** A token brought by the address, and what the page knows of it. */
export interface Arrival {
  token: string
  // Neither empty nor too long: one that is not is never sent, and taken as refused.
  usable: boolean
  // Its claims' `sub`, null when they cannot be read.
  sub: string | null
  // The conversation its claims name, when usable as one.
  conv: number | null
  // Sent once without an answer: the server may have used it already.
  sent: boolean
}

function claims(token: string): Record<string, unknown> | null {
  const part = token.split('.')[1]
  if (part === undefined || part === '' || !/^[A-Za-z0-9_-]+$/.test(part)) return null
  try {
    const base64 = part.replace(/-/g, '+').replace(/_/g, '/')
    const binary = window.atob(base64 + '='.repeat((4 - (base64.length % 4)) % 4))
    const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0))
    const given: unknown = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes))
    return typeof given === 'object' && given !== null && !Array.isArray(given) ? (given as Record<string, unknown>) : null
  } catch {
    return null
  }
}

/** 1 to 19 digits not starting with 0, or a positive whole number, either one the browser holds exactly. */
function conversationOf(value: unknown): number | null {
  if (typeof value === 'number') return Number.isSafeInteger(value) && value > 0 ? value : null
  if (typeof value !== 'string' || !/^[1-9]\d{0,18}$/.test(value)) return null
  const id = Number(value)
  return Number.isSafeInteger(id) ? id : null
}

function arrivalOf(token: string): Arrival {
  const usable = token.length > 0 && token.length <= TOKEN_MAX
  const read = usable ? claims(token) : null
  return {
    token,
    usable,
    sub: typeof read?.sub === 'string' ? read.sub : null,
    conv: read === null ? null : conversationOf(read.conv),
    sent: false,
  }
}

/** The token in the address, taken out of it at once; null when the fragment is not one. */
export function takeArrival(): Arrival | null {
  const { hash, pathname, search } = window.location
  if (!hash.startsWith(FRAGMENT)) return null
  window.history.replaceState(window.history.state, '', `${pathname}${search}`)
  return arrivalOf(hash.slice(FRAGMENT.length))
}

// What the address brought as the page opened, read once whatever React runs twice.
let opened: Arrival | null = null
let openedRead = false

/** The token the page was opened with, the same each time it is asked for. */
export function arrivalOnOpening(): Arrival | null {
  if (!openedRead) {
    openedRead = true
    opened = takeArrival()
  }
  return opened
}

/** Let go of the token the page was opened with: the page holds it from then on, and drops it when done. */
export function forgetOpening(): void {
  opened = null
}

/** The same CRM user: the session bound to one, and the token's claims naming it, letter for letter. */
export function sameCrmUser(arrival: Arrival, crmUserRef: string | null): boolean {
  return crmUserRef !== null && arrival.sub !== null && arrival.sub === crmUserRef
}

/** crm-opening-phone: from the address to the inbox or another card. */
export function CrmOpening({ look }: { look: Look }) {
  const words = WORKBENCH_CRM_TEXT[look.lang]
  return (
    <StatePage look={look}>
      <div className="wb-heads" aria-live="polite">
        <h1 className="wb-title">{words.crm_open}</h1>
      </div>
    </StatePage>
  )
}

/** crm-switch-*, crm-switching-phone: someone else is signed in; switch or stay. */
export function CrmSwitch({
  look,
  username,
  busy,
  onSwitch,
  onStay,
}: {
  look: Look
  username: string
  busy: boolean
  onSwitch: () => void
  onStay: () => void
}) {
  const words = WORKBENCH_CRM_TEXT[look.lang]
  return (
    <StatePage look={look}>
      <div className="wb-heads">
        <h1 className="wb-title">{words.sw_h}</h1>
        <p className="wb-sub wb-crm-name">{withName(words.sw_sub, username)}</p>
        <p className="wb-sub">{words.sw_care}</p>
      </div>
      <div className="wb-crm-acts">
        <button type="button" className="wb-primary" disabled={busy} onClick={onSwitch}>
          {busy ? words.sw_going : words.sw_go}
        </button>
        <button type="button" className="wb-secondary wb-crm-stay" disabled={busy} onClick={onStay}>
          {withName(words.sw_stay, username)}
        </button>
      </div>
    </StatePage>
  )
}

/**
 * crm-link-*, crm-paused-phone: the link refused, or signing in paused. One
 * button: back to the inbox when someone was signed in before it was sent, else
 * to the sign-in.
 */
export function CrmRefused({
  look,
  paused,
  signedIn,
  onInbox,
  onSignIn,
}: {
  look: Look
  paused: boolean
  signedIn: boolean
  onInbox: () => void
  onSignIn: () => void
}) {
  const words = WORKBENCH_CRM_TEXT[look.lang]
  return (
    <StatePage look={look}>
      <div className="wb-heads">
        <h1 className="wb-title">{paused ? words.pause_h : words.link_h}</h1>
        {paused ? (
          <p className="wb-sub">{words.pause_sub}</p>
        ) : (
          <>
            <p className="wb-sub">{words.link_sub}</p>
            <p className="wb-sub">{words.link_help}</p>
          </>
        )}
      </div>
      <div className="wb-crm-acts">
        <button type="button" className="wb-secondary" onClick={signedIn ? onInbox : onSignIn}>
          {signedIn ? words.link_inbox : words.link_in}
        </button>
      </div>
    </StatePage>
  )
}

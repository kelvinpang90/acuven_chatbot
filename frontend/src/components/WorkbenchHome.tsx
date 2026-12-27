import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type MouseEvent } from 'react'
import { ApiError } from '../api'
import { WORKBENCH_CRM_TEXT } from '../i18n/workbenchCrm'
import { accountName, WORKBENCH_INBOX_TEXT } from '../i18n/workbenchInbox'
import { WORKBENCH_SETTINGS_TEXT } from '../i18n/workbenchSettings'
import {
  ANSWER_WAIT_MS,
  changesFeed,
  readConversation,
  readSession,
  type WorkbenchNamed,
  type WorkbenchSession,
} from '../workbenchApi'
import WorkbenchChat from './WorkbenchChat'
import { Brand, Company, Controls, NoticeBox, type Look, type Notice } from './WorkbenchFrame'
import WorkbenchList, { Chevron } from './WorkbenchList'
import { AlertsBell, AlertsPopup, useAlerts } from './WorkbenchNotices'
import type { PresenceHooks } from './WorkbenchPresence'
import { replyDesk, type DeskHooks } from './WorkbenchReply'
import WorkbenchSettings, { LeaveAsk, NotLead, type SettingsHooks } from './WorkbenchSettings'

// What a signed-in person sees (CHAT-TASK-092): who they are and, since
// CHAT-TASK-104, the buttons to change the password and to sign out.
//
// Since CHAT-TASK-106 the body is the inbox: from 1000 pixels the list on the
// left and, on the right, the conversation open (CHAT-TASK-107) or, with none,
// a word to pick one over the grid and the company's mark (inbox-none);
// narrower, the list alone, and a conversation opened covers it, header and
// all, with a button back, as the browser's back is since CHAT-TASK-174. The
// list stays drawn under it, hidden, so that going back finds it scrolled
// where it was; the focus goes to the row that was open
// or, when that row has left the list, to the filter picked. Opening another
// conversation drops the one before, answers still to come included. Wide, or
// from 360 pixels high, the whole page is the window's height; only the list
// and the messages scroll. Narrow and under 360 pixels high, the list alone
// lets the whole page scroll too, a conversation open not: going back scrolls
// the page to where it was when the conversation was opened from the list, as
// far as it still goes, before the row gets the focus (CHAT-TASK-142).
//
// Since CHAT-TASK-105 the header is the inbox's (inbox-desktop, inbox-phone):
// from 1000 pixels wide it is as it was; narrower, only the mark and the
// account button, which opens the account menu (inbox-phone-menu) with the
// rest. Only one of the two headers is drawn, picked with matchMedia, and the
// menu is on the page only while open: the username shown is then one element
// of its own, which the browser acceptance's login step looks for. The notices
// -- a password changed, a sign-out not confirmed, a session changed in another
// tab -- are a band under the header (inbox-lost), each in its colour.
//
// A username too long for its place is cut with an ellipsis and kept whole in
// the title; the role beside it is never cut. On the wide header, when the
// buttons do not fit on the line, they go to the next one; their words never wrap.
//
// Since CHAT-TASK-108 the list asks for the changes and tells each answer to
// the chat open, through one feed for the page's life; while its rounds keep
// failing, "connection lost" is a yellow band under the header (inbox-lost),
// said politely, gone once a round works again.
//
// Since CHAT-TASK-109 the replies too, and what is written in each reply box,
// in one desk for the page's life (WorkbenchReply.tsx): in memory only, and
// gone with the page.
//
// Since CHAT-TASK-110, `recheck`: a request refused for its anti-forgery
// token (403 csrf_failed) most likely means someone signed in again in another
// tab. The session is read again. Another username, a password to change, or
// no conversation given to check by: the page starts over as on opening
// (`onRestart`), and the conversations and words held in memory go with it.
// The same username is not yet the same person, a username being unique only
// within one company: the conversation given is read, with `background`, and
// only one that reads is the same person, whose new token is taken from then
// on, nothing else changed (`same`); a 404 there is someone else, and the page
// starts over. Any other failure changes nothing, the old token kept
// (`unsure`). How the person is told apart, and starting over, are decided
// and done here alone; whoever calls only reads the result.
//
// Since CHAT-TASK-113 the row online or away, at the top of the list, checks
// the session with `recheck` too (WorkbenchPresence.tsx).
//
// Since CHAT-TASK-117 the groups the list's latest answer gave go to the chat
// open, whose dialog sends a chat to one of them.
//
// Since CHAT-TASK-119 both headers have the alerts' bell (WorkbenchNotices.tsx),
// on the narrow one beside the account button; what it shows is kept here, so
// that it outlasts the header it is in. An alert with a conversation opens it
// as its row does; narrow, a conversation open covers the header and closes them.
//
// Since CHAT-TASK-120 a supervisor has the settings (WorkbenchSettings.tsx):
// on the wide header the page's name is two buttons, `inbox` and `set`, the one
// shown marked `aria-current`; narrow, `set` is in the account menu, under the
// language and theme. A colleague's header and menu are as they were. The
// address stays the same, so opening the page again finds the chats. The
// settings are drawn over the inbox, which is not taken off the page but hidden,
// from screen readers and the keyboard too: the changes, the presence and the
// alerts' count go on, and back from the settings the list, the chat open, what
// is half written and where each was scrolled are as they were; the focus goes
// back to `set`, narrow to the account button. Narrow, the settings have a header
// of their own, without the bell. An alert with a conversation, pressed there,
// leaves the settings and opens it.
//
// Since CHAT-TASK-121 the settings change things (WorkbenchSettings.tsx). While
// a change is on its way `inbox` is off, as the settings' own parts and back
// are. With changes not saved, going back to the chats, changing the password,
// signing out and an alert's conversation first ask `leave_h`: leave drops them
// and goes where it was going; keep editing, Esc and the close button stay.
// Asked while saving, the question closes itself and goes on once they are
// saved, and stays when they are not. A change refused as supervisor_only reads
// the session again (`demoted`): no longer a supervisor, or the session not
// read, the settings and the question go, the header is a colleague's from then
// on, and the page says so (settings-not-lead), with a button back to the chats.
//
// Since CHAT-TASK-127 the page may come in from the CRM (WorkbenchCrm.tsx): the
// conversation it came for is opened at once (`start`), as a row is, whether in
// the list or not; or, the one it came for not seen, the list says `not_opened`,
// a yellow band under `lost`, until any conversation is opened or another
// notice comes. An account bound to a CRM user (crm-chat-*, crm-menu-phone) has
// no password, so no button to change one, wide or narrow; narrow, the header
// of a conversation open says, last, who is signed in (`as_me`). And `recheck`
// tells people apart by the CRM user first: both bound to the same one is the
// same person, the new token taken whatever the conversation says, so that
// words half written stay; only one bound, or two different ones, someone
// else; neither, as CHAT-TASK-110 has it.
//
// Since CHAT-TASK-128 a chat shown no longer to be seen keeps the words in its
// box until another is opened or the list is gone back to (the desk's `leave`);
// opened again, from its row back in the list, it is as any other (`reopen`).
// While it is shown gone it is not the chat open: `recheck`, given it, checks by
// the list's first row instead, and with none starts over, the words with it.
//
// Since CHAT-TASK-129 the list asks the desk whether the chat open is shown
// gone, which it then does not hold; one the changes say is gone the chat
// shows gone as a 404 (WorkbenchChat.tsx), and the rest leave the list.
//
// Since CHAT-TASK-151 the chat is told when the settings or settings-not-lead
// cover it (`covered`), and stops what it plays (WorkbenchPlayer.tsx).
//
// Since CHAT-TASK-174 the browser's back, narrow, is the page's own back. While
// a conversation, the settings or settings-not-lead cover the list, the history
// has one entry of the page's, at the same address, known by its state; wide,
// never. Back from it closes the one on top as its back button would, leave_h,
// the focus and where things were scrolled included, and nothing while the
// settings save; whatever still covers the list then adds it again at once, the
// settings over a chat included. Nothing covering any more for another reason --
// the page's back, the window widened, the chat staying open -- or the page left,
// to the sign-in or started over, it is taken off with history.back(), once: one
// on its way off is not taken off again, and a chat opened meanwhile stays open,
// the entry added again for it once the first is gone. One left by a refresh, or
// come to again by forward, is taken off too when nothing covers. A fragment
// navigated to is not back. The conversation the CRM opened adds none, so back
// goes where the person came from. The dialogs, the account menu and the alerts
// have no entry: a dialog over a chat closes with it. While the page is up the
// browser restores no scroll position, so that going back does (CHAT-TASK-142).

/** What `recheck` found: the same person, the new token in use; the page started over or moved on; not known. */
export type SessionCheck = 'same' | 'moved' | 'unsure'

const WIDE = '(min-width: 1000px)'

function followWidth(onChange: () => void): () => void {
  const query = window.matchMedia(WIDE)
  query.addEventListener('change', onChange)
  return () => query.removeEventListener('change', onChange)
}

function isWide(): boolean {
  return window.matchMedia(WIDE).matches
}

// The entry of the history the page adds while something covers the list,
// narrow (CHAT-TASK-174): known by its state, and at most one, whichever page
// is up, so that a page started over does not take it off a second time.
const MARK = 'workbenchCovered'
// None; added, the page's; taken off with history.back(), its popstate still to come.
let entry: 'none' | 'added' | 'removing' = 'none'
// Where it was added: a popstate at another address is a fragment navigated to, not back.
let markedAt = ''
// The page up, told of each popstate; `ours` when it is the one of an entry taken off.
// One page at a time: a second one up would take the first's place here.
let popped: ((ours: boolean) => void) | null = null
let listening = false

function onMark(): boolean {
  const state: unknown = window.history.state
  return typeof state === 'object' && state !== null && (state as Record<string, unknown>)[MARK] === true
}

// For the page's life, not the component's: the popstate of an entry taken off may come after it has gone.
function followHistory() {
  if (listening) return
  listening = true
  window.addEventListener('popstate', () => {
    const ours = entry === 'removing'
    if (ours) entry = 'none'
    popped?.(ours)
  })
}

function mark() {
  window.history.pushState({ [MARK]: true }, '')
  entry = 'added'
  markedAt = window.location.href
}

// Taken off when it is the entry the page is on; one a fragment was navigated to over is let go.
function unmark() {
  if (entry !== 'added') return
  if (onMark()) {
    entry = 'removing'
    window.history.back()
  } else {
    entry = 'none'
  }
}

export default function WorkbenchHome({
  look,
  session,
  brought = null,
  start = null,
  notOpened = false,
  onPassword,
  onSignOut,
  onLost,
  onRestart,
  onSession,
}: {
  look: Look
  session: WorkbenchSession
  brought?: Notice | null
  /** The conversation to open first: the one come for from the CRM. */
  start?: number | null
  /** Come from the CRM for a conversation that could not be opened. */
  notOpened?: boolean
  onPassword: () => void
  /** Resolves true once the page has moved on, false when signing out could not be confirmed. */
  onSignOut: () => Promise<boolean>
  /** A read refused: true when the page takes it in hand, the session having ended or wanting a new password. */
  onLost: (failure: unknown) => boolean
  /** Start over as on opening: the session read and the page picked by it, nothing of this one kept. */
  onRestart: () => void
  /** The same person's session, read again: its token is the one to send from now on. */
  onSession: (session: WorkbenchSession) => void
}) {
  const { t } = look
  const wide = useSyncExternalStore(followWidth, isWide)
  const [notice, setNotice] = useState<Notice | null>(brought)
  const [busy, setBusy] = useState(false)
  const [menu, setMenu] = useState(false)
  // Set at once, before the disabled button is drawn: a double click signs out once.
  const sending = useRef(false)
  const account = useRef<HTMLButtonElement>(null)
  const refocus = useRef(false)
  const [opened, setOpened] = useState<number | null>(start)
  // The conversation the CRM opened, until another is opened or the list gone back to: no entry of the history for it.
  const [direct, setDirect] = useState(start !== null)
  const [missed, setMissed] = useState(notOpened)
  // Bound to a CRM user: no password to change.
  const fromCrm = session.crm_user_ref !== null
  const [gone, setGone] = useState<{ id: number } | null>(null)
  // One more each time a conversation found gone is opened again, its row being back.
  const [visit, setVisit] = useState(0)
  const [feed] = useState(changesFeed)
  const [groups, setGroups] = useState<WorkbenchNamed[]>([])
  // The anti-forgery token to send: the session's, or the one `recheck` found, at once.
  const token = useRef(session.csrf_token)
  const signedIn = useRef(session)
  const restart = useRef(onRestart)
  const renewed = useRef(onSession)
  const lostRef = useRef(onLost)
  // What the desk needs of the page, as the page is when an answer comes.
  const hooks = useRef<DeskHooks>({
    csrfToken: session.csrf_token,
    feed,
    lost: onLost,
    gone: (id) => setGone({ id }),
    username: session.username,
    supervisor: session.role === 'supervisor',
    recheck,
  })
  const [desk] = useState(() => replyDesk(() => ({ ...hooks.current, csrfToken: token.current })))
  // What the row online or away needs: the token as it is now, and `recheck`, which reads only refs.
  const [presence] = useState<PresenceHooks>(() => ({ csrfToken: () => token.current, recheck }))
  const [disconnected, setDisconnected] = useState(false)
  const pane = useRef<HTMLDivElement>(null)
  // The conversation just closed with the back button, whose row gets the focus.
  const closed = useRef<number | null>(null)
  // Where the page was scrolled when a conversation was opened from the list, to go back to.
  const listScroll = useRef(0)
  // Found no longer a supervisor by a change of the settings refused: a colleague's header from then on.
  const [demoted, setDemoted] = useState(false)
  const [notLead, setNotLead] = useState(false)
  const supervisor = session.role === 'supervisor' && !demoted
  const role = supervisor ? t.lead : t.agent
  // The settings over the inbox; a supervisor's only.
  const [settings, setSettings] = useState(false)
  const inSettings = settings && supervisor
  // The settings' changes not saved, at once; a change of them on its way; the way out asked about.
  const unsaved = useRef(false)
  const [changed, setChanged] = useState(false)
  const [saving, setSaving] = useState(false)
  // Each asking its own, by `asked`: the browser's back may ask again before the last one's close has come.
  const [leaving, setLeaving] = useState<{ go: () => void; asked: number } | null>(null)
  const asked = useRef(0)
  const setButton = useRef<HTMLButtonElement>(null)
  // Back from the settings by their own buttons: the focus goes back to where they were opened.
  const backFocus = useRef(false)
  const covered = !wide && opened !== null
  // Narrow, the settings cover the whole page, its header included.
  const settingsCover = inSettings && !wide
  // Narrow, something over the list: the history has the page's entry.
  const marked = !wide && ((opened !== null && !direct) || inSettings || notLead)
  // The browser's back, as the page's own back of what is on top: given each render.
  const wentBack = useRef<() => boolean>(() => false)
  // One more for each popstate the page heeds, so that the entry is looked at again.
  const [, setPops] = useState(0)
  const words = WORKBENCH_INBOX_TEXT[look.lang]
  const setWords = WORKBENCH_SETTINGS_TEXT[look.lang]
  const crmWords = WORKBENCH_CRM_TEXT[look.lang]
  // What the list checks the session by, given by the list each render.
  const checker = useRef<() => number | null>(() => null)
  const alerts = useAlerts(feed, {
    csrfToken: () => token.current,
    recheck,
    checkBy: () => checker.current(),
    lost: (failure) => lostRef.current(failure),
    openChat: (id) => guard(() => openChat(id)),
  })
  // What the settings' changes need of the page: the token as it is now, and the session checked.
  const [settingsHooks] = useState<SettingsHooks>(() => ({
    csrfToken: () => token.current,
    recheck,
    checkBy: () => checker.current(),
    demoted: demote,
  }))

  useEffect(() => {
    signedIn.current = session
    restart.current = onRestart
    renewed.current = onSession
    lostRef.current = onLost
    hooks.current = {
      csrfToken: session.csrf_token,
      feed,
      lost: onLost,
      gone: (id) => setGone({ id }),
      username: session.username,
      supervisor: session.role === 'supervisor',
      recheck,
    }
  })

  // Before the page is drawn: back does as the back button drawn says, off while saving.
  useLayoutEffect(() => {
    wentBack.current = goneBack
  })

  useEffect(() => {
    token.current = session.csrf_token
  }, [session.csrf_token])

  // The browser's back, narrow, as the comment at the top says. While the page
  // is up the browser restores no scroll position: going back does (CHAT-TASK-142).
  useEffect(() => {
    followHistory()
    const restoring = window.history.scrollRestoration
    window.history.scrollRestoration = 'manual'
    popped = (ours) => {
      if (!ours) {
        const on = onMark()
        if (entry === 'added') {
          if (on || window.location.href !== markedAt) return
          entry = 'none'
          // Still covered -- leave_h asked, the settings saving, a chat under them:
          // the entry again at once, before what is asked is drawn.
          if (wentBack.current()) mark()
        } else if (on) {
          // Come to one left behind, forward or back: closed as from it, and the page's again.
          wentBack.current()
          entry = 'added'
          markedAt = window.location.href
        } else {
          return
        }
      }
      setPops((count) => count + 1)
    }
    // Left by a refresh: the page's again, and taken off below when nothing covers the list.
    if (entry === 'none' && onMark()) {
      entry = 'added'
      markedAt = window.location.href
    }
    return () => {
      popped = null
      window.history.scrollRestoration = restoring
      unmark()
    }
  }, [])

  // Added while something covers the list, taken off once nothing does; added
  // again once one being taken off is gone. Each render, not on `marked` alone:
  // back from the settings over a chat, the entry is gone and the chat still covers.
  useEffect(() => {
    if (marked && entry === 'none') mark()
    else if (!marked) unmark()
  })

  // The session read again and the person checked, as the comment at the top says.
  async function recheck(given: number | null): Promise<SessionCheck> {
    // One found gone is not to be checked by: as with no chat open, the list's first row (CHAT-TASK-128).
    const conversation = given !== null && desk.of(given).lost !== null ? checker.current() : given
    const before = signedIn.current
    let fresh: WorkbenchSession
    try {
      fresh = await readSession()
    } catch (failure) {
      return lostRef.current(failure) ? 'moved' : 'unsure'
    }
    if (fresh.must_change_password) {
      restart.current()
      return 'moved'
    }
    // Bound to a CRM user, either of them: the same one is the same person, whatever the conversation.
    if (before.crm_user_ref !== null || fresh.crm_user_ref !== null) {
      if (before.crm_user_ref !== fresh.crm_user_ref) {
        restart.current()
        return 'moved'
      }
      token.current = fresh.csrf_token
      renewed.current(fresh)
      return 'same'
    }
    if (fresh.username !== before.username || conversation === null) {
      restart.current()
      return 'moved'
    }
    try {
      await readConversation(conversation, null, { background: true, wait: ANSWER_WAIT_MS })
    } catch (failure) {
      if (lostRef.current(failure)) return 'moved'
      if (!(failure instanceof ApiError && failure.status === 404)) return 'unsure'
      restart.current()
      return 'moved'
    }
    token.current = fresh.csrf_token
    renewed.current(fresh)
    return 'same'
  }

  // A change of the settings refused as supervisor_only: the session read again,
  // its role and token taken. Still a supervisor, `lead`; else, or not read, the
  // settings make way for settings-not-lead. Only refs and setters, as `recheck`.
  async function demote(): Promise<'lead' | 'moved'> {
    const before = signedIn.current
    let fresh: WorkbenchSession | null = null
    try {
      fresh = await readSession()
    } catch (failure) {
      if (lostRef.current(failure)) return 'moved'
    }
    if (fresh !== null) {
      if (fresh.username !== before.username || fresh.must_change_password) {
        restart.current()
        return 'moved'
      }
      token.current = fresh.csrf_token
      renewed.current(fresh)
      if (fresh.role === 'supervisor') return 'lead'
    }
    setDemoted(true)
    setNotLead(true)
    setSettings(false)
    setLeaving(null)
    noteChanged(false)
    setSaving(false)
    return 'moved'
  }

  function noteChanged(on: boolean) {
    unsaved.current = on
    setChanged(on)
  }

  /** Go, or first ask leave_h while the settings have changes not saved. */
  function guard(go: () => void) {
    if (inSettings && unsaved.current) setLeaving({ go, asked: (asked.current += 1) })
    else go()
  }

  // Asked while saving and saved meanwhile: the question closes itself, and on it goes.
  useEffect(() => {
    if (leaving === null || changed) return
    setLeaving(null)
    leaving.go()
  }, [leaving, changed])

  function leaveNow() {
    if (leaving === null) return
    setLeaving(null)
    leaving.go()
  }

  // The menu belongs to the narrow header: widened, it goes with it, and does
  // not come back by itself when narrowed again.
  useEffect(() => {
    if (wide) setMenu(false)
  }, [wide])

  // The alerts go with the header a conversation, or the settings, cover.
  useEffect(() => {
    if (covered || settingsCover) alerts.close()
  })

  // Back from the settings, the focus on the button that opened them: `set`, narrow the account button.
  useEffect(() => {
    if (inSettings || notLead || !backFocus.current) return
    backFocus.current = false
    ;(wide ? setButton.current : account.current)?.focus()
  }, [inSettings, notLead, wide])

  // Closed, the focus goes back to the button that opened it.
  useEffect(() => {
    if (menu || !refocus.current) return
    refocus.current = false
    account.current?.focus()
  }, [menu])

  // Back from the chat, the list and the page are where they were: the focus on
  // its row, not scrolled to it, or on the filter picked when the row is no longer there.
  useEffect(() => {
    const id = closed.current
    if (opened !== null || id === null) return
    closed.current = null
    window.scrollTo(0, listScroll.current)
    const root = pane.current
    const row = root?.querySelector<HTMLElement>(`[data-conversation="${id}"]`)
    const target = row ?? root?.querySelector<HTMLElement>('.wb-tabs [aria-pressed="true"]')
    target?.focus({ preventScroll: true })
  }, [opened])

  function closeMenu() {
    refocus.current = true
    setMenu(false)
  }

  function openSettings() {
    setMenu(false)
    setSettings(true)
  }

  function leaveSettings() {
    if (!inSettings) return
    backFocus.current = true
    setSettings(false)
  }

  // Back from settings-not-lead.
  function leaveNotLead() {
    backFocus.current = true
    setNotLead(false)
  }

  // From a row, or from an alert, which leaves the settings. The words of a
  // chat shown gone go once another is opened; opened again, it is as any other.
  function openChat(id: number) {
    setSettings(false)
    setNotLead(false)
    setMissed(false)
    setDirect(false)
    if (opened === null) listScroll.current = window.scrollY
    if (opened !== null && opened !== id) desk.leave(opened)
    desk.reopen(id)
    if (id !== opened) setOpened(id)
    else if (gone?.id === id) setVisit((count) => count + 1)
    if (gone?.id === id) setGone(null)
  }

  function backToList() {
    if (opened !== null) desk.leave(opened)
    closed.current = opened
    setOpened(null)
    setDirect(false)
  }

  // The browser's back, narrow: what the page's back of the top one does, leave_h
  // included; nothing while the settings save, their back being off then. Whether
  // something still covers the list after it, the changes not saved read as they are now.
  function goneBack(): boolean {
    if (wide) return false
    const chatCovers = opened !== null && !direct
    if (inSettings) {
      if (saving || unsaved.current) {
        if (!saving) guard(leaveSettings)
        return true
      }
      leaveSettings()
      return chatCovers || notLead
    }
    if (notLead) {
      leaveNotLead()
      return chatCovers
    }
    if (opened !== null) backToList()
    return false
  }

  async function signOut() {
    if (sending.current) return
    sending.current = true
    setBusy(true)
    setNotice(null)
    const moved = await onSignOut()
    if (moved) return
    sending.current = false
    setBusy(false)
    closeMenu()
    setMissed(false)
    setNotice('not_out')
  }

  return (
    <div className={`wb-page wb-home${covered ? ' wb-covered' : ''}${settingsCover ? ' wb-set-covered' : ''}`}>
      {wide ? (
        <header className="wb-home-bar">
          <Brand size={36} />
          {supervisor ? (
            <nav className="wb-pages">
              <button
                type="button"
                aria-current={inSettings ? undefined : 'page'}
                disabled={inSettings && saving}
                onClick={() => guard(leaveSettings)}
              >
                {t.inbox}
              </button>
              <button
                ref={setButton}
                type="button"
                aria-current={inSettings ? 'page' : undefined}
                onClick={() => setSettings(true)}
              >
                {setWords.set}
              </button>
            </nav>
          ) : (
            <span className="wb-page-name">{t.inbox}</span>
          )}
          <div className="wb-who">
            <span className="wb-user" title={session.username}>
              {session.username}
            </span>
            <span className="wb-role">{role}</span>
          </div>
          <AlertsBell alerts={alerts} lang={look.lang} />
          <Controls look={look} />
          <div className="wb-home-actions">
            {!fromCrm && (
              <button type="button" className="wb-secondary" disabled={busy} onClick={() => guard(onPassword)}>
                {t.ch_h}
              </button>
            )}
            <button type="button" className="wb-secondary" disabled={busy} onClick={() => guard(() => void signOut())}>
              {t.out}
            </button>
          </div>
        </header>
      ) : (
        <header className="wb-phone-bar" inert={settingsCover}>
          <Brand size={36} />
          <div className="wb-tools">
            <AlertsBell alerts={alerts} lang={look.lang} />
            <button
              ref={account}
              type="button"
              className="wb-account"
              aria-haspopup="dialog"
              aria-expanded={menu}
              aria-label={accountName(look.lang, session.username)}
              onClick={() => setMenu(true)}
            >
              <span className="wb-account-name" title={session.username}>
                {session.username}
              </span>
              <Chevron />
            </button>
          </div>
        </header>
      )}
      {notice && <NoticeBox t={t} notice={notice} strip />}
      {disconnected && (
        <div className="wb-notice wb-notice-warn wb-notice-strip" role="status">
          {words.lost}
        </div>
      )}
      {missed && !notice && (
        <div className="wb-notice wb-notice-warn wb-notice-strip" role="alert">
          {crmWords.not_opened}
        </div>
      )}
      {menu && !wide && (
        <AccountMenu
          look={look}
          username={session.username}
          role={role}
          busy={busy}
          onClose={closeMenu}
          onSettings={supervisor ? openSettings : undefined}
          onPassword={fromCrm ? undefined : () => guard(onPassword)}
          onSignOut={() => guard(() => void signOut())}
        />
      )}
      {leaving && (
        <LeaveAsk
          key={leaving.asked}
          lang={look.lang}
          onStay={() => setLeaving((now) => (now === leaving ? null : now))}
          onLeave={leaveNow}
        />
      )}
      {alerts.open && !covered && !settingsCover && <AlertsPopup alerts={alerts} lang={look.lang} t={t} wide={wide} />}
      {/* The settings over the inbox, which stays laid out under them, so that it keeps where it was scrolled. */}
      <div className="wb-main">
        <div
          ref={pane}
          className={inSettings || notLead ? 'wb-desk wb-desk-away' : 'wb-desk'}
          inert={inSettings || notLead}
        >
          <WorkbenchList
            lang={look.lang}
            t={t}
            username={session.username}
            selected={opened}
            gone={gone}
            feed={feed}
            onOpen={openChat}
            onConnection={setDisconnected}
            onLost={onLost}
            presence={presence}
            onGroups={setGroups}
            checkWith={checker}
            lostOf={(id) => desk.of(id).lost !== null}
          />
          {opened !== null ? (
            <WorkbenchChat
              key={`${opened}-${visit}`}
              id={opened}
              lang={look.lang}
              t={t}
              username={session.username}
              supervisor={session.role === 'supervisor'}
              feed={feed}
              desk={desk}
              groups={groups}
              onBack={wide ? undefined : backToList}
              asMe={wide || !fromCrm ? undefined : session.username}
              covered={inSettings || notLead}
              onGone={(id) => setGone({ id })}
              onLost={onLost}
            />
          ) : (
            wide && (
              <div className="wb-pane">
                <div className="wb-pane-blank wb-blank wb-grid">
                  <h2>{words.none_h}</h2>
                  <p>{words.none_sub}</p>
                </div>
                <footer className="wb-foot wb-pane-foot wb-grid">
                  <Company />
                </footer>
              </div>
            )
          )}
        </div>
        {inSettings && (
          <WorkbenchSettings
            lang={look.lang}
            t={t}
            wide={wide}
            busy={saving}
            hooks={settingsHooks}
            onBack={() => guard(leaveSettings)}
            onLost={onLost}
            onBusy={setSaving}
            onChanged={noteChanged}
            ask={guard}
          />
        )}
        {notLead && <NotLead lang={look.lang} onBack={leaveNotLead} />}
      </div>
    </div>
  )
}

/**
 * The account menu on a narrow screen: who is signed in, the language and
 * theme, a supervisor's settings, changing the password and signing out. The
 * browser's own modal dialog, so the focus stays in it; the close button, Esc
 * and a click outside all close it. It sits against the bottom edge.
 */
function AccountMenu({
  look,
  username,
  role,
  busy,
  onClose,
  onSettings,
  onPassword,
  onSignOut,
}: {
  look: Look
  username: string
  role: string
  busy: boolean
  onClose: () => void
  /** A supervisor's only. */
  onSettings?: () => void
  /** Not for an account come from the CRM, which has no password. */
  onPassword?: () => void
  onSignOut: () => void
}) {
  const { t } = look
  const words = WORKBENCH_INBOX_TEXT[look.lang]
  const dialog = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const shown = dialog.current
    if (shown && !shown.open) shown.showModal()
  }, [])

  // The sheet fills the dialog: a click on the dialog itself is on its backdrop.
  function outside(event: MouseEvent<HTMLDialogElement>) {
    if (event.target === event.currentTarget) onClose()
  }

  return (
    <dialog ref={dialog} className="wb-menu" aria-label={words.account} onClose={onClose} onClick={outside}>
      <div className="wb-sheet">
        <div className="wb-sheet-head">
          <div className="wb-who">
            <span className="wb-user" title={username}>
              {username}
            </span>
            <span className="wb-role">{role}</span>
          </div>
          <button type="button" className="wb-close" aria-label={words.close} title={words.close} onClick={onClose}>
            <Cross />
          </button>
        </div>
        <Controls look={look} />
        {onSettings && (
          <button type="button" className="wb-secondary" disabled={busy} onClick={onSettings}>
            {WORKBENCH_SETTINGS_TEXT[look.lang].set}
          </button>
        )}
        {onPassword && (
          <button type="button" className="wb-secondary" disabled={busy} onClick={onPassword}>
            {t.ch_h}
          </button>
        )}
        <button type="button" className="wb-secondary" disabled={busy} onClick={onSignOut}>
          {t.out}
        </button>
      </div>
    </dialog>
  )
}

function Cross() {
  return (
    <svg
      aria-hidden="true"
      width="22"
      height="22"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M6 6l12 12M18 6L6 18" />
    </svg>
  )
}

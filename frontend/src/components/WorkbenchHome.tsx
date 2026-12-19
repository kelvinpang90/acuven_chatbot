import { useRef, useState } from 'react'
import type { WorkbenchSession } from '../workbenchApi'
import { ChatbotMark, Rings, Wires } from './WorkbenchArt'
import { Brand, Company, Controls, NoticeBox, type Look, type Notice } from './WorkbenchFrame'

// What a signed-in person sees for now (CHAT-TASK-092), after the boards
// home-desktop and home-phone: who they are and that the inbox is on its way,
// and, since CHAT-TASK-104, the buttons to change the password and to sign out,
// with the notices of state-password-changed and state-sign-out-failed above
// the content. The conversations come after that.
//
// A username too long for its line is cut with an ellipsis and kept whole in
// the title; the role beside it is never cut. When the buttons do not fit on
// the line, they go to the next one; their words never wrap.

export default function WorkbenchHome({
  look,
  session,
  brought = null,
  onPassword,
  onSignOut,
}: {
  look: Look
  session: WorkbenchSession
  brought?: Notice | null
  onPassword: () => void
  /** Resolves true once the page has moved on, false when signing out could not be confirmed. */
  onSignOut: () => Promise<boolean>
}) {
  const { t } = look
  const [notice, setNotice] = useState<Notice | null>(brought)
  const [busy, setBusy] = useState(false)
  // Set at once, before the disabled button is drawn: a double click signs out once.
  const sending = useRef(false)

  async function signOut() {
    if (sending.current) return
    sending.current = true
    setBusy(true)
    setNotice(null)
    const moved = await onSignOut()
    if (moved) return
    sending.current = false
    setBusy(false)
    setNotice('not_out')
  }

  return (
    <div className="wb-page wb-home">
      <header className="wb-home-bar">
        <Brand />
        <span className="wb-page-name">{t.inbox}</span>
        <span className="wb-home-break" aria-hidden="true" />
        <div className="wb-who">
          <span className="wb-user" title={session.username}>
            {session.username}
          </span>
          <span className="wb-role">{session.role === 'supervisor' ? t.lead : t.agent}</span>
        </div>
        <Controls look={look} />
        <div className="wb-home-actions">
          <button type="button" className="wb-secondary" disabled={busy} onClick={onPassword}>
            <span className="wb-on-desk">{t.ch_h}</span>
            <span className="wb-on-phone">{t.ch_short}</span>
          </button>
          <button type="button" className="wb-secondary" disabled={busy} onClick={signOut}>
            {t.out}
          </button>
        </div>
      </header>
      <div className="wb-home-body wb-grid">
        <Wires name="home-desk" />
        <Wires name="home-phone" />
        {notice && (
          <div className="wb-home-notice">
            <NoticeBox t={t} notice={notice} />
          </div>
        )}
        <main className="wb-home-main">
          <div className="wb-orbit">
            <Rings />
            <ChatbotMark size={76} />
          </div>
          <h1 className="wb-home-title">{t.home_h}</h1>
          <p className="wb-home-sub">{t.home_sub}</p>
        </main>
        <footer className="wb-foot wb-home-foot">
          <Company />
        </footer>
      </div>
    </div>
  )
}

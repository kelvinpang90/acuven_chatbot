import type { WorkbenchSession } from '../workbenchApi'
import { ChatbotMark, Rings, Wires } from './WorkbenchArt'
import { Brand, Company, Controls, type Look } from './WorkbenchFrame'

// What a signed-in person sees for now (CHAT-TASK-092), after the boards
// home-desktop and home-phone: who they are and that the inbox is on its way.
// Changing the password and signing out join the header in CHAT-TASK-104, the
// conversations after that.
//
// A username too long for its line is cut with an ellipsis and kept whole in
// the title; the role beside it is never cut.

export default function WorkbenchHome({ look, session }: { look: Look; session: WorkbenchSession }) {
  const { t } = look
  return (
    <div className="wb-page wb-home">
      <header className="wb-home-bar">
        <Brand />
        <span className="wb-page-name">{t.inbox}</span>
        <div className="wb-who">
          <span className="wb-user" title={session.username}>
            {session.username}
          </span>
          <span className="wb-role">{session.role === 'supervisor' ? t.lead : t.agent}</span>
        </div>
        <Controls look={look} />
      </header>
      <div className="wb-home-body wb-grid">
        <Wires name="home-desk" />
        <Wires name="home-phone" />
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

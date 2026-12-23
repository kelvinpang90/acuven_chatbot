import type { ReactNode } from 'react'
import { WORKBENCH_LANGS, type WorkbenchLang, type WorkbenchText } from '../i18n/workbench'
import { AcuvenMark, ChatbotMark, SampleChat, ThemeIcons, Wires } from './WorkbenchArt'

// What every workbench screen shares (CHAT-TASK-092): the language and theme
// buttons in the top right, the two names, the frame of the three whole-page
// states -- reading, switched off, can't connect -- which are a card in the
// middle at any width, and the frame the sign-in and the change of password
// share (CHAT-TASK-104). And the notices, each with its colour.

export type WorkbenchTheme = 'light' | 'dark'

/** Every notice a page shows above its form or its content. */
export type Notice =
  | 'wrong'
  | 'locked'
  | 'crowded'
  | 'in_fail'
  | 'expired'
  | 'unsure'
  | 'not_saved'
  | 'other_tab'
  | 'changed'
  | 'not_out'
  | 'out_tab'
  // Signed out, an account come from the CRM: where `expired` is (CHAT-TASK-127).
  | 'crm_out'

/** What a page carries to the next one after the session is read again. */
export type Carried = 'changed' | 'other_tab' | 'out_tab'

/** The frame's words: workbench.ts's, and the one notice COPY-CRM.md adds to them. */
export type FrameText = WorkbenchText & Record<'crm_out', string>

// Red for what went wrong, yellow for a wait or a warning, green only for a
// password changed (docs/design/workbench/README.md).
const TONE: Record<Notice, string> = {
  wrong: 'wb-notice wb-notice-err',
  locked: 'wb-notice wb-notice-err',
  in_fail: 'wb-notice wb-notice-err',
  not_saved: 'wb-notice wb-notice-err',
  not_out: 'wb-notice wb-notice-err',
  crowded: 'wb-notice wb-notice-warn',
  expired: 'wb-notice wb-notice-warn',
  unsure: 'wb-notice wb-notice-warn',
  other_tab: 'wb-notice wb-notice-warn',
  out_tab: 'wb-notice wb-notice-warn',
  crm_out: 'wb-notice wb-notice-warn',
  changed: 'wb-notice wb-notice-ok',
}

/**
 * A notice, kept as its key so that it follows the language. `strip` is the
 * signed-in page's: one band across the page under its header (inbox-lost).
 */
export function NoticeBox({ t, notice, strip = false }: { t: FrameText; notice: Notice; strip?: boolean }) {
  return (
    <div className={strip ? `${TONE[notice]} wb-notice-strip` : TONE[notice]} role="alert">
      {t[notice]}
    </div>
  )
}

/** The language and theme picked, the words in that language, and how to change either. */
export interface Look {
  lang: WorkbenchLang
  theme: WorkbenchTheme
  t: FrameText
  onLang: (lang: WorkbenchLang) => void
  onTheme: () => void
}

export function Controls({ look }: { look: Look }) {
  const { t } = look
  // The button names the theme it switches to, and shows it: a moon on white.
  const name = look.theme === 'light' ? t.to_dark : t.to_light
  return (
    <div className="wb-controls">
      <div className="wb-langs" role="group" aria-label={t.lang_label}>
        {WORKBENCH_LANGS.map(({ code, label, htmlLang }) => (
          <button
            key={code}
            type="button"
            lang={htmlLang}
            aria-pressed={code === look.lang}
            onClick={() => look.onLang(code)}
          >
            {label}
          </button>
        ))}
      </div>
      <button type="button" className="wb-theme" aria-label={name} title={name} onClick={look.onTheme}>
        <ThemeIcons />
      </button>
    </div>
  )
}

/** The mark and the product's name. */
export function Brand({ size = 34 }: { size?: number }) {
  return (
    <div className="wb-brand">
      <ChatbotMark size={size} />
      <span className="wb-brand-name">AI Chatbot</span>
    </div>
  )
}

/** The company's mark and name, at the foot of a page. */
export function Company({ large = false }: { large?: boolean }) {
  return (
    <div className="wb-company">
      {large ? <AcuvenMark width={38} height={26} /> : <AcuvenMark width={33} height={22} />}
      <span className="wb-company-name">
        Acuven <span className="wb-company-tech">Technology</span>
      </span>
    </div>
  )
}

/**
 * The sign-in's frame, which the change of password shares: from 1000 pixels
 * wide the sample chat takes the left half; narrower, only the sign-in shows a
 * strip of it above the form.
 */
export function SidePage({ look, strip = false, children }: { look: Look; strip?: boolean; children: ReactNode }) {
  const { t } = look
  return (
    <div className="wb-page wb-login">
      <section className="wb-hero wb-grid">
        <Wires name="hero" />
        <div className="wb-hero-top">
          <Brand size={44} />
        </div>
        <div className="wb-hero-body">
          <p className="wb-hero-title">{t.hero}</p>
          <SampleChat t={t} />
        </div>
        <div className="wb-hero-foot">
          <Company large />
        </div>
      </section>

      <div className="wb-side wb-grid">
        <header className="wb-bar">
          <Brand />
          <Controls look={look} />
        </header>
        {strip && (
          <div className="wb-strip wb-grid">
            <Wires name="strip" />
            <SampleChat t={t} short />
          </div>
        )}
        <div className="wb-center">
          <main className="wb-login-card">{children}</main>
        </div>
        <footer className="wb-foot">
          <Company />
        </footer>
      </div>
    </div>
  )
}

/** One of the whole-page states: the header, a card in the middle, the company at the foot. */
export function StatePage({ look, children }: { look: Look; children: ReactNode }) {
  return (
    <div className="wb-page wb-grid wb-state">
      <Wires name="state" />
      <header className="wb-bar">
        <Brand />
        <Controls look={look} />
      </header>
      <div className="wb-center">
        <main className="wb-card">{children}</main>
      </div>
      <footer className="wb-foot">
        <Company />
      </footer>
    </div>
  )
}

import { useId } from 'react'
import type { WorkbenchText } from '../i18n/workbench'

// The workbench's drawings, moved over from the boards in docs/design/workbench/
// (CHAT-TASK-092): the two marks, the circuit lines, the rings on the empty
// inbox and the short sample chat. All of it is decoration and hidden from
// screen readers. Colours come from the --wb-* classes in Workbench.css, except
// the Acuven mark's four gradient stops, which stay the same in both themes.

// A gradient is found by id, and the same mark is drawn more than once on a page.
function useSvgId(): string {
  return useId().replace(/[^a-zA-Z0-9_-]/g, '')
}

/** The AI Chatbot mark: a speech bubble with two eyes and a signal on top. */
export function ChatbotMark({ size }: { size: number }) {
  const id = `wb-mark-${useSvgId()}`
  return (
    <svg aria-hidden="true" className="wb-mark" width={size} height={size} viewBox="0 0 48 48" fill="none">
      <defs>
        <linearGradient id={id} x1="4" y1="6" x2="44" y2="44" gradientUnits="userSpaceOnUse">
          <stop className="wb-stop-mark" />
          <stop className="wb-stop-accent" offset="1" />
        </linearGradient>
      </defs>
      <path className="wb-mark-tip" d="M24 5v7" strokeWidth="3" />
      <circle className="wb-mark-dot" cx="24" cy="4.5" r="3.5" />
      <path
        d="M13 11h22a9 9 0 0 1 9 9v10a9 9 0 0 1-9 9H23l-10 7v-7a9 9 0 0 1-9-9V20a9 9 0 0 1 9-9z"
        fill={`url(#${id})`}
      />
      <rect className="wb-mark-eye" x="14.5" y="19" width="5" height="11" rx="2.5" />
      <rect className="wb-mark-eye" x="28.5" y="19" width="5" height="11" rx="2.5" />
    </svg>
  )
}

/** Acuven Technology's mark, traced from the website's icon. */
export function AcuvenMark({ width, height }: { width: number; height: number }) {
  const id = useSvgId()
  return (
    <svg aria-hidden="true" className="wb-mark" width={width} height={height} viewBox="634 354 292 197">
      <defs>
        <linearGradient id={`wb-al-${id}`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#009dff" />
          <stop offset="1" stopColor="#0a4fe6" />
        </linearGradient>
        <linearGradient id={`wb-ar-${id}`} x1="0" y1="0" x2="0.6" y2="1">
          <stop offset="0" stopColor="#0090ff" />
          <stop offset="1" stopColor="#12307c" />
        </linearGradient>
      </defs>
      <path d="M737 360L765 360L752 412L697 515L765 515L748 545L640 545Z" fill={`url(#wb-al-${id})`} />
      <path d="M765 360L861 545L820 545L752 412Z" fill={`url(#wb-ar-${id})`} />
      <path className="wb-brand-edge" d="M765 360L861 545" strokeWidth="4" />
      <path className="wb-brand-stroke" d="M884 420L920 420L867 512L848 484Z" />
    </svg>
  )
}

// Three lines each: one across the top that steps down and back up, one down
// the right that jogs out and back, one across the bottom that steps up and
// back down; a node where each bends. The numbers are the boards'.
interface WireLayout {
  width: number
  height: number
  top: [y: number, bend: number, back: number]
  side: [x: number, out: number, back: number]
  low: [y: number, bend: number, back: number]
}

export type WireName = 'hero' | 'strip' | 'home-desk' | 'home-phone' | 'state'

const WIRES: Record<WireName, WireLayout> = {
  hero: { width: 720, height: 800, top: [128, 245, 562], side: [605, 96, 400], low: [672, 144, 504] },
  strip: { width: 390, height: 200, top: [32, 133, 304], side: [328, 24, 100], low: [168, 78, 273] },
  'home-desk': { width: 1280, height: 720, top: [115, 435, 998], side: [1075, 86, 360], low: [605, 256, 896] },
  'home-phone': { width: 390, height: 700, top: [112, 133, 304], side: [328, 84, 350], low: [588, 78, 273] },
  state: { width: 480, height: 800, top: [128, 163, 374], side: [403, 96, 400], low: [672, 96, 336] },
}

/** The circuit lines behind a page, with light running along them. Cut off at their own box. */
export function Wires({ name }: { name: WireName }) {
  const { width: w, height: h, top, side, low } = WIRES[name]
  const lines = [
    { d: `M0 ${top[0]}H${top[1]}l40 40H${top[2]}l34 -34H${w}`, offset: -60 },
    { d: `M${side[0]} 0V${side[1]}l46 46V${side[2]}l-36 36V${h}`, offset: -180 },
    { d: `M0 ${low[0]}H${low[1]}l48 -48H${low[2]}l60 60H${w}`, offset: -300 },
  ]
  const nodes = [
    [top[1] + 40, top[0] + 40],
    [side[0] + 46, side[2]],
    [low[1] + 48, low[0] - 48],
    [top[2], top[0] + 40],
  ]
  return (
    <div className={`wb-wires wb-wires-${name}`} aria-hidden="true">
      <svg aria-hidden="true" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="xMidYMid slice" fill="none">
        {lines.map(({ d, offset }) => (
          <g key={d}>
            <path className="wb-wire" d={d} strokeWidth="1.5" />
            <path
              className="wb-flow"
              d={d}
              strokeWidth="2"
              strokeLinecap="round"
              strokeDasharray="46 520"
              strokeDashoffset={offset}
            />
          </g>
        ))}
        {nodes.map(([cx, cy]) => (
          <g key={`${cx} ${cy}`}>
            <circle className="wb-node-glow" cx={cx} cy={cy} r="9" fillOpacity="0.28" />
            <circle className="wb-node" cx={cx} cy={cy} r="3.5" />
          </g>
        ))}
      </svg>
    </div>
  )
}

/** The rings around the mark on the empty inbox. */
export function Rings() {
  return (
    <svg aria-hidden="true" className="wb-rings" width="180" height="180" viewBox="0 0 180 180" fill="none">
      <circle className="wb-ring" cx="90" cy="90" r="62" strokeWidth="1.5" />
      <circle className="wb-ring" cx="90" cy="90" r="86" strokeWidth="1.5" strokeDasharray="3 8" />
      <circle className="wb-ring-mark" cx="134" cy="46" r="5" />
      <circle className="wb-ring-accent" cx="28" cy="90" r="4" />
      <circle className="wb-ring-passed" cx="133" cy="165" r="4" />
    </svg>
  )
}

/** A customer, the bot answering, and the hand-over; `short` is the phone's two lines. */
export function SampleChat({ t, short = false }: { t: WorkbenchText; short?: boolean }) {
  return (
    <div className="wb-chat" aria-hidden="true">
      <div className="wb-ask">{t.q}</div>
      {!short && (
        <div className="wb-tag wb-tag-tool">
          <span className="wb-dot wb-pulse" />
          {t.tool}
        </div>
      )}
      <div className="wb-answer">
        <div className="wb-reply">{t.a}</div>
        <ChatbotMark size={30} />
      </div>
      {!short && <div className="wb-ask">{t.m}</div>}
      {!short && (
        <div className="wb-tag wb-tag-passed">
          <span className="wb-dot wb-pulse" />
          {t.passed}
        </div>
      )}
    </div>
  )
}

/** The theme button's two pictures; the stylesheet shows the one for the other theme. */
export function ThemeIcons() {
  return (
    <>
      <svg
        aria-hidden="true"
        className="wb-to-light"
        width="20"
        height="20"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <circle cx="12" cy="12" r="4.2" />
        <path d="M12 2.5v2.6M12 18.9v2.6M2.5 12h2.6M18.9 12h2.6M5.3 5.3l1.8 1.8M16.9 16.9l1.8 1.8M5.3 18.7l1.8-1.8M16.9 7.1l1.8-1.8" />
      </svg>
      <svg
        aria-hidden="true"
        className="wb-to-dark"
        width="20"
        height="20"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M20 14.2A8.3 8.3 0 0 1 9.8 4a8.3 8.3 0 1 0 10.2 10.2z" />
      </svg>
    </>
  )
}

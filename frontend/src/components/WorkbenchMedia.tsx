import { useEffect, useId, useRef, useState } from 'react'
import { WORKBENCH_TEXT, type WorkbenchLang } from '../i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../i18n/workbenchInbox'
import { WORKBENCH_MEDIA_TEXT, type WorkbenchMediaText } from '../i18n/workbenchMedia'
import {
  checkOriginal,
  mediaAddress,
  momentIn,
  type WorkbenchMedia as Media,
  type WorkbenchMediaKind,
  type WorkbenchMessage,
} from '../workbenchApi'
import { Clip, Voice } from './WorkbenchPlayer'

// A message with its original (CHAT-TASK-150), after the boards media-desktop,
// media-phone, media-kinds, media-view, media-states and media-trouble, and the
// rules in docs/design/workbench/README.md's last section. The chat draws it in
// place of the words when the message has `media`; the side, the colours, who
// sent it and when are the chat's, as for any other.
//
// The marker the backend wrote for the original is not shown: only the one at
// the very start, with the space after it, and for a file the part that is its
// file name and the space after that. What is left is the caption. A voice
// message's body is what it said, unless it is the marker alone. A screen
// reader is told the kind and the caption or what was said, not the marker.
//
// A photo stored and shown in place is a fixed 4:3 box, which opens the whole
// of it in a dialog, as the chat's other dialogs: the browser's own, Esc and
// the close button closing it, the focus back on the photo. A sticker stored
// and shown in place is 128 pixels square, with no bubble. A voice message and
// a video stored and to be played in place are WorkbenchPlayer.tsx's (CHAT-TASK-151).
// Anything else stored, an image, a sticker, a voice message or a video the
// backend will not show in place among them, is a file: the card is the button
// that downloads it. One not stored is a card that is not pressed, saying why.
//
// A photo or sticker that does not load, and a file about to be downloaded,
// first asks whether the original is still there (checkOriginal). A refusal
// because the session ended or wants a new password is the page's (`onLost`);
// anything else, there or not, is `not_loaded` with Try again, which loads
// that one again, or asks again before downloading. A file there is handed to
// the browser to download by a link with `download`, never opened in the page.
//
// A voice message or a video that does not play asks the same, the browser's
// error not telling a file it cannot play from one it could not read: not
// there, or no answer, `not_loaded` with Try again, which loads it anew; there,
// `cant_play`, a card with Download, downloading as a file does. What was said
// and the caption stay under either. A voice message the customer sent with
// nothing said writes `no_words` under its bar, but only once it is a minute
// old, the words perhaps still on their way until then; one of ours writes
// nothing.

const MARKERS = ['[photo]', '[video]', '[voice]', '[document]', '[sticker]']
const VOICE_MARKER = '[voice]'

const KIND_WORD: Record<WorkbenchMediaKind, keyof WorkbenchMediaText> = {
  image: 'photo',
  video: 'video',
  audio: 'voice',
  document: 'file',
  sticker: 'sticker',
}

const KIB = 1024
const MIB = 1024 * 1024

// How long a customer's voice message waits for what it said before `no_words`.
const WORDS_WAIT_MS = 60_000

/** The message's original, null for none. */
export function mediaOf(message: WorkbenchMessage): Media | null {
  return message.media ?? null
}

/** The word for the kind of an original: Photo, Voice message, File... */
export function kindWord(media: Media, lang: WorkbenchLang): string {
  return WORKBENCH_MEDIA_TEXT[lang][KIND_WORD[media.kind]]
}

/** What the message says beside its original: a caption, or for a voice message what it said, null for nothing. */
export function saidWith(body: string, media: Media): { caption: string; words: string | null } {
  if (media.kind === 'audio') return { caption: '', words: body === VOICE_MARKER ? null : body }
  const marker = MARKERS.find((each) => body.startsWith(each))
  if (marker === undefined) return { caption: body, words: null }
  let rest = withoutSpace(body.slice(marker.length))
  const name = media.filename
  if (media.kind === 'document' && name && rest.startsWith(name) && (rest.length === name.length || rest[name.length] === ' ')) {
    rest = withoutSpace(rest.slice(name.length))
  }
  return { caption: rest, words: null }
}

function withoutSpace(text: string): string {
  return text.startsWith(' ') ? text.slice(1) : text
}

/** What a screen reader is told of a message that comes, before who sent it and when. */
export function spokenOf(message: WorkbenchMessage, lang: WorkbenchLang): string {
  const media = mediaOf(message)
  if (media === null) return message.body
  const { caption, words } = saidWith(message.body, media)
  const said = words ?? caption
  return said === '' ? kindWord(media, lang) : `${kindWord(media, lang)} ${said}`
}

/** By 1024: under 1 MB whole KB, rounded up, at least 1; from there MB to one place, rounded. */
export function sizeOf(bytes: number): string {
  if (bytes < MIB) return `${Math.max(1, Math.ceil(bytes / KIB))} KB`
  return `${(Math.round((bytes / MIB) * 10) / 10).toFixed(1)} MB`
}

/** The file name's suffix, in capitals; null when it has none. */
function typeOf(filename: string | null): string | null {
  if (filename === null) return null
  const dot = filename.lastIndexOf('.')
  if (dot <= 0 || dot === filename.length - 1) return null
  return filename.slice(dot + 1).toUpperCase()
}

// Loading it in place: as it should, being asked whether it is there, not
// loaded, or there and not to be played by this browser.
type Trouble = 'none' | 'asking' | 'not_loaded' | 'cant_play'

export default function WorkbenchMedia({
  chat,
  message,
  media,
  moment,
  lang,
  onLost,
}: {
  /** The conversation's id. */
  chat: number
  message: WorkbenchMessage
  media: Media
  moment: Date
  lang: WorkbenchLang
  /** True when the page has taken the failure in hand and is moving on. */
  onLost: (failure: unknown) => boolean
}) {
  const words = WORKBENCH_MEDIA_TEXT[lang]
  const retry = WORKBENCH_TEXT[lang].retry
  const [trouble, setTrouble] = useState<Trouble>('none')
  // One more for each Try again of a photo or sticker: a new image, asked anew.
  const [attempt, setAttempt] = useState(0)
  // The download asked for and not handed to the browser.
  const [unfetched, setUnfetched] = useState(false)
  const [viewing, setViewing] = useState(false)
  const fetching = useRef(false)
  const mounted = useRef(true)
  const shot = useRef<HTMLButtonElement>(null)
  const viewed = useRef(false)
  const lost = useRef(onLost)

  useEffect(() => {
    lost.current = onLost
  })

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  // The dialog closed: the focus back on the photo.
  useEffect(() => {
    if (viewing) {
      viewed.current = true
      return
    }
    if (!viewed.current) return
    viewed.current = false
    shot.current?.focus()
  }, [viewing])

  // A customer's voice message with nothing said: `no_words` once a minute old, then by itself.
  const madeAt = Date.parse(message.created_at)
  const [ripe, setRipe] = useState(() => Date.now() - madeAt >= WORDS_WAIT_MS)
  const waitsWords = message.role === 'user' && media.kind === 'audio' && message.body === VOICE_MARKER
  useEffect(() => {
    if (ripe || !waitsWords) return
    const timer = window.setTimeout(() => setRipe(true), Math.max(0, madeAt + WORDS_WAIT_MS - Date.now()))
    return () => window.clearTimeout(timer)
  }, [ripe, waitsWords, madeAt])

  const ours = message.role !== 'user'
  const name = media.kind === 'document' ? (media.filename ?? words.file) : kindWord(media, lang)
  const { caption, words: spoken } = saidWith(message.body, media)
  const address = mediaAddress(chat, message.id)
  const stored = media.status === 'stored'
  const inPlace = stored && media.inline && (media.kind === 'image' || media.kind === 'sticker')
  const played = stored && media.inline && (media.kind === 'audio' || media.kind === 'video')

  // It did not load, or did not play: whether it is there tells which, and the page may have to move on.
  function failed() {
    if (trouble !== 'none') return
    setTrouble('asking')
    checkOriginal(chat, message.id).then(
      () => {
        if (mounted.current) setTrouble(played ? 'cant_play' : 'not_loaded')
      },
      (failure: unknown) => {
        if (mounted.current && !lost.current(failure)) setTrouble('not_loaded')
      },
    )
  }

  function loadAgain() {
    setTrouble('none')
    setAttempt((count) => count + 1)
  }

  function download() {
    if (fetching.current) return
    fetching.current = true
    checkOriginal(chat, message.id).then(
      () => {
        fetching.current = false
        if (!mounted.current) return
        setUnfetched(false)
        const link = document.createElement('a')
        link.href = mediaAddress(chat, message.id, true)
        link.download = ''
        link.hidden = true
        document.body.append(link)
        link.click()
        link.remove()
      },
      (failure: unknown) => {
        fetching.current = false
        if (mounted.current && !lost.current(failure)) setUnfetched(true)
      },
    )
  }

  const said = (
    <>
      {spoken !== null && (
        <p className="wb-transcript">
          <small>{words.words}</small>
          {spoken}
        </p>
      )}
      {played && waitsWords && ripe && (
        <p className="wb-transcript wb-no-words">
          <small>{words.no_words}</small>
        </p>
      )}
      {caption !== '' && <p className="wb-caption">{caption}</p>}
    </>
  )

  if (!stored) {
    const why =
      media.status === 'pending'
        ? words.getting
        : media.status === 'too_large'
          ? words.too_big
          : media.status === 'expired'
            ? words.gone_file
            : ours
              ? words.missed_ours
              : words.missed
    return (
      <div className="wb-bubble wb-bubble-media">
        <Card kind={media.kind} name={name} facts={why} idle={media.status === 'pending' ? 'coming' : 'idle'} />
        {said}
      </div>
    )
  }

  if ((inPlace || played) && trouble === 'not_loaded') {
    return (
      <div className="wb-bubble wb-bubble-media">
        <Card kind={media.kind} name={name} facts={words.not_loaded} idle="idle" />
        <button type="button" className="wb-link wb-media-link" onClick={loadAgain}>
          {retry}
        </button>
        {said}
      </div>
    )
  }

  if (played && trouble === 'cant_play') {
    return (
      <div className="wb-bubble wb-bubble-media">
        <Card kind={media.kind} name={name} facts={unfetched ? words.not_loaded : words.cant_play} idle="idle" />
        <button type="button" className="wb-link wb-media-link" onClick={download}>
          {unfetched ? retry : words.download}
        </button>
        {said}
      </div>
    )
  }

  if (played) {
    return (
      <div className={media.kind === 'audio' ? 'wb-bubble wb-bubble-media wb-bubble-voice' : 'wb-bubble wb-bubble-media'}>
        {media.kind === 'audio' ? (
          <Voice key={attempt} address={address} lang={lang} onFailed={failed} />
        ) : (
          <Clip key={attempt} address={address} lang={lang} onFailed={failed} />
        )}
        {said}
      </div>
    )
  }

  if (inPlace && media.kind === 'sticker') {
    return (
      <>
        <img key={attempt} className="wb-sticker" src={address} alt={words.sticker} onError={failed} />
        {caption !== '' && <div className="wb-bubble">{caption}</div>}
      </>
    )
  }

  if (inPlace) {
    return (
      <div className="wb-bubble wb-bubble-media">
        <button ref={shot} type="button" className="wb-shot" aria-label={words.open_photo} onClick={() => setViewing(true)}>
          <img key={attempt} src={address} alt="" onError={failed} />
        </button>
        {said}
        {viewing && (
          <Viewer
            address={address}
            title={`${words.photo} · ${momentIn(moment, lang)}`}
            caption={caption}
            alt={caption === '' ? words.photo : caption}
            lang={lang}
            unfetched={unfetched}
            onDownload={download}
            onClose={() => setViewing(false)}
          />
        )}
      </div>
    )
  }

  const size = media.bytes === null ? null : sizeOf(media.bytes)
  const type = typeOf(media.filename) ?? words.file
  const facts = media.kind !== 'document' ? (size ?? '') : size === null ? type : `${type} · ${size}`
  return (
    <>
      <div className="wb-bubble wb-bubble-media">
        {unfetched ? (
          <>
            <Card kind={media.kind} name={name} facts={words.not_loaded} idle="idle" />
            <button type="button" className="wb-link wb-media-link" onClick={download}>
              {retry}
            </button>
          </>
        ) : (
          <button type="button" className="wb-file" aria-label={`${words.download} ${name}`} onClick={download}>
            <CardFacts kind={media.kind} name={name} facts={facts} idle={null} />
            <DownloadArrow />
          </button>
        )}
        {said}
      </div>
      {!ours && <div className="wb-media-note">{words.from_customer}</div>}
    </>
  )
}

/** A card that is not pressed: the kind's icon, the name, and what is to be said of it. */
function Card({ kind, name, facts, idle }: { kind: WorkbenchMediaKind; name: string; facts: string; idle: 'idle' | 'coming' }) {
  return (
    <div className="wb-file">
      <CardFacts kind={kind} name={name} facts={facts} idle={idle} />
    </div>
  )
}

function CardFacts({
  kind,
  name,
  facts,
  idle,
}: {
  kind: WorkbenchMediaKind
  name: string
  facts: string
  idle: 'idle' | 'coming' | null
}) {
  return (
    <>
      <span className={idle === null ? 'wb-file-icon' : `wb-file-icon wb-file-icon-${idle}`}>
        <KindIcon kind={kind} />
      </span>
      <span className="wb-facts">
        <strong title={name}>{name}</strong>
        {facts !== '' && <span>{facts}</span>}
      </span>
    </>
  )
}

/** The photo whole: the browser's own modal dialog, named by its title. */
function Viewer({
  address,
  title,
  caption,
  alt,
  lang,
  unfetched,
  onDownload,
  onClose,
}: {
  address: string
  title: string
  caption: string
  alt: string
  lang: WorkbenchLang
  unfetched: boolean
  onDownload: () => void
  onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const heading = useId()
  const words = WORKBENCH_MEDIA_TEXT[lang]
  const close = WORKBENCH_INBOX_TEXT[lang].close

  useEffect(() => {
    const shown = dialog.current
    if (shown && !shown.open) shown.showModal()
  }, [])

  return (
    <dialog ref={dialog} className="wb-menu wb-viewer" aria-labelledby={heading} onClose={onClose}>
      <div className="wb-sheet">
        <div className="wb-sheet-head">
          <h2 id={heading} className="wb-sheet-title">
            {title}
          </h2>
          <div className="wb-viewer-ends">
            <button type="button" className="wb-secondary" onClick={onDownload}>
              {words.download}
            </button>
            <button type="button" className="wb-close" aria-label={close} title={close} onClick={onClose}>
              <Cross />
            </button>
          </div>
        </div>
        {unfetched && <p className="wb-viewer-said">{words.not_loaded}</p>}
        <img src={address} alt={alt} />
        {caption !== '' && <p className="wb-viewer-caption">{caption}</p>}
      </div>
    </dialog>
  )
}

function KindIcon({ kind }: { kind: WorkbenchMediaKind }) {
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
      {kind === 'document' && <path d="M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6" />}
      {kind === 'video' && (
        <>
          <rect x="3" y="6" width="12" height="12" rx="2.5" />
          <path d="M15 11l6-3.5v9L15 13" />
        </>
      )}
      {kind === 'audio' && (
        <>
          <rect x="9" y="3" width="6" height="11" rx="3" />
          <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3" />
        </>
      )}
      {(kind === 'image' || kind === 'sticker') && (
        <>
          <rect x="3" y="5" width="18" height="14" rx="2.5" />
          <circle cx="8.5" cy="10" r="1.6" />
          <path d="M4 17l5-4 3.5 2.5L16 12l4.5 4" />
        </>
      )}
    </svg>
  )
}

function DownloadArrow() {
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
      <path d="M12 4v11M7.5 11l4.5 4.5 4.5-4.5M5 20h14" />
    </svg>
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

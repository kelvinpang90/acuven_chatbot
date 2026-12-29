import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type RefObject } from 'react'
import type { WorkbenchLang } from '../i18n/workbench'
import { WORKBENCH_MEDIA_TEXT } from '../i18n/workbenchMedia'

// Playing a voice message or a video in the chat (CHAT-TASK-151), after the
// boards media-desktop, media-phone, media-kinds and media-trouble, and the
// rules in docs/design/workbench/README.md's last section. WorkbenchMedia.tsx
// draws one of these for an original stored that the backend says may be
// played in place, and takes over when it does not play.
//
// A voice message is a bar of its own over the browser's audio: Play or Pause,
// the position, which is dragged or moved by the keyboard, thin to the eye and
// 44 pixels to press, and how far it has played, with the length once it is
// known. A length not read yet, or read as forever as some OGG files are, is
// not written. A video plays in its own box: before it starts, its first frame,
// Play, and its length in the corner when known; once started, the browser's
// own controls, the picture whole. Neither plays by itself, and both read only
// what tells their length (`preload="metadata"`) until played.
//
// One plays at a time: one starting stops the one playing before, a voice
// message or a video. One taken off the page stops, and the chat stops the one
// playing when it goes or is covered (stopPlaying); another tab chosen in the
// browser does not.

let playing: HTMLMediaElement | null = null

// Each press of an arrow moves the position this far; Page Up and Page Down further.
const STEP_S = 5
const PAGE_S = 30

/** `element` starts playing: the one playing before stops. */
function takeTurn(element: HTMLMediaElement) {
  if (playing !== null && playing !== element) playing.pause()
  playing = element
}

/** Whatever plays stops. */
export function stopPlaying() {
  playing?.pause()
  playing = null
}

function play(element: HTMLMediaElement) {
  takeTurn(element)
  // Refused, or stopped before it began: the element's own events say what came of it.
  element.play().catch(() => {})
}

/** The element is taken off the page: it stops, and is no longer the one playing. */
function useLetGo(ref: RefObject<HTMLMediaElement | null>) {
  useEffect(() => {
    const element = ref.current
    return () => {
      if (element === null) return
      element.pause()
      if (playing === element) playing = null
    }
  }, [ref])
}

/** The length, null while not known or read as forever. */
function lengthOf(element: HTMLMediaElement): number | null {
  const { duration } = element
  return Number.isFinite(duration) && duration > 0 ? duration : null
}

/** Seconds as the boards write them: 0:04, 12:30, 1:02:03. */
function clockOf(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds))
  const hours = Math.floor(whole / 3600)
  const minutes = Math.floor((whole % 3600) / 60)
  const rest = String(whole % 60).padStart(2, '0')
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, '0')}:${rest}` : `${minutes}:${rest}`
}

/** A voice message's bar: Play or Pause, the position, and the time. */
export function Voice({ address, lang, onFailed }: { address: string; lang: WorkbenchLang; onFailed: () => void }) {
  const words = WORKBENCH_MEDIA_TEXT[lang]
  const sound = useRef<HTMLAudioElement>(null)
  const [on, setOn] = useState(false)
  const [at, setAt] = useState(0)
  const [length, setLength] = useState<number | null>(null)
  useLetGo(sound)

  function toggle() {
    const element = sound.current
    if (element === null) return
    if (element.paused) play(element)
    else element.pause()
  }

  function seekTo(time: number) {
    const element = sound.current
    if (element === null || length === null) return
    const to = Math.min(length, Math.max(0, time))
    element.currentTime = to
    setAt(to)
  }

  function keyed(event: KeyboardEvent<HTMLInputElement>) {
    if (length === null) return
    const by: Record<string, number> = {
      ArrowRight: STEP_S,
      ArrowUp: STEP_S,
      ArrowLeft: -STEP_S,
      ArrowDown: -STEP_S,
      PageUp: PAGE_S,
      PageDown: -PAGE_S,
    }
    let to: number
    if (event.key === 'Home') to = 0
    else if (event.key === 'End') to = length
    else if (event.key in by) to = at + by[event.key]
    else return
    event.preventDefault()
    seekTo(to)
  }

  const known = (element: HTMLMediaElement) => setLength(lengthOf(element))
  const time = length === null ? clockOf(at) : `${clockOf(at)} / ${clockOf(length)}`
  const done = length === null ? 0 : Math.min(100, (at / length) * 100)
  const name = on ? words.pause : words.play
  return (
    <div className="wb-player">
      <audio
        ref={sound}
        src={address}
        preload="metadata"
        onPlay={(event) => {
          takeTurn(event.currentTarget)
          setOn(true)
        }}
        onPause={() => setOn(false)}
        onEnded={() => setOn(false)}
        onTimeUpdate={(event) => setAt(event.currentTarget.currentTime)}
        onLoadedMetadata={(event) => known(event.currentTarget)}
        onDurationChange={(event) => known(event.currentTarget)}
        onError={onFailed}
      />
      <button type="button" className="wb-play" aria-label={name} title={name} onClick={toggle}>
        <PlayIcon on={on} />
      </button>
      <input
        type="range"
        className="wb-seek"
        aria-label={words.seek}
        aria-valuetext={time}
        min={0}
        max={length ?? 0}
        step="any"
        value={length === null ? 0 : Math.min(at, length)}
        disabled={length === null}
        style={{ '--wb-done': `${done}%` } as CSSProperties}
        onChange={(event) => seekTo(Number(event.currentTarget.value))}
        onKeyDown={keyed}
      />
      <span className="wb-clock">{time}</span>
    </div>
  )
}

/** A video in its box: its first frame and Play, then the browser's own controls. */
export function Clip({ address, lang, onFailed }: { address: string; lang: WorkbenchLang; onFailed: () => void }) {
  const words = WORKBENCH_MEDIA_TEXT[lang]
  const clip = useRef<HTMLVideoElement>(null)
  const [started, setStarted] = useState(false)
  const [length, setLength] = useState<number | null>(null)
  useLetGo(clip)

  // Play is gone once pressed: the focus on the video, whose controls the keyboard has.
  useEffect(() => {
    if (started) clip.current?.focus({ preventScroll: true })
  }, [started])

  function start() {
    const element = clip.current
    if (element === null) return
    setStarted(true)
    play(element)
  }

  const known = (element: HTMLMediaElement) => setLength(lengthOf(element))
  return (
    <div className={started ? 'wb-shot wb-clip wb-clip-on' : 'wb-shot wb-clip'}>
      <video
        ref={clip}
        src={address}
        preload="metadata"
        playsInline
        controls={started}
        aria-label={words.video}
        onPlay={(event) => {
          takeTurn(event.currentTarget)
          setStarted(true)
        }}
        onLoadedMetadata={(event) => known(event.currentTarget)}
        onDurationChange={(event) => known(event.currentTarget)}
        onError={onFailed}
      />
      {!started && (
        <button type="button" className="wb-play" aria-label={words.play} title={words.play} onClick={start}>
          <PlayIcon on={false} />
        </button>
      )}
      {!started && length !== null && <span className="wb-length">{clockOf(length)}</span>}
    </div>
  )
}

function PlayIcon({ on }: { on: boolean }) {
  return (
    <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="currentColor">
      <path d={on ? 'M7 5h4v14H7zM13 5h4v14h-4z' : 'M8 5.5v13l11-6.5z'} />
    </svg>
  )
}

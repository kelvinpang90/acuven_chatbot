import type { Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_MEDIA_TEXT } from '../src/i18n/workbenchMedia'
import { WORKBENCH_SETTINGS_TEXT } from '../src/i18n/workbenchSettings'
import type { WorkbenchMessage } from '../src/workbenchApi'
import {
  WORKBENCH_GROUPS,
  WORKBENCH_LIST,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchChanges,
  workbenchDetail,
  workbenchMedia,
  workbenchMessage,
  workbenchMoment,
  workbenchSettings,
  workbenchSound,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// Playing a voice message or a video in a conversation (CHAT-TASK-151), held to
// the boards media-desktop, media-phone, media-kinds and media-trouble and the
// rules in the README's last section: the voice message's bar, its position by
// mouse and keyboard, its length known or not; what was said under it; one
// playing at a time, and nothing once the chat is covered or another opened; a
// video in its box; one the browser cannot play, and one that did not load;
// and one playing while the chat is read again.
//
// The sounds are silence made by the test (workbenchSound). A video is played
// by the same file: a browser plays a sound in a video element too, which is
// all the page has to do with it, and a test needs no codec to make one.

declare global {
  interface Window {
    // Every audio or video element the page asked to play, each once, in the order first asked.
    played: HTMLMediaElement[]
  }
}

const SESSION = '/api/workbench/session'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
const CHAT = 101
const SUMMARY = WORKBENCH_ROWS[0]
const NOW = workbenchMoment('15:00')
const EN = WORKBENCH_MEDIA_TEXT.en
const RETRY = WORKBENCH_TEXT.en.retry

const SIGNED_IN: Reply = { status: 200, body: WORKBENCH_SESSION }
const GARBLED: Reply = { status: 200, bytes: 'OggS but not a sound at all', type: 'audio/ogg' }

const SPOKEN = 'Oh, and we’ll only get in around nine. Is that too late?'

function sound(seconds: number): Reply {
  return { status: 200, bytes: workbenchSound(seconds), type: 'audio/wav' }
}

function mediaPath(message: number): string {
  return `${CONVERSATIONS}/${CHAT}/messages/${message}/media`
}

/** The requests made for an original, as `range …` or `whole`. */
function originalCalls(backend: FakeBackend, message: number): string[] {
  return backend.calls
    .filter((call) => call.method === 'GET' && call.path === mediaPath(message))
    .map((call) => (call.headers.range === undefined ? 'whole' : `range ${call.headers.range}`))
}

function voice(id: number, body = '[voice]', fields: Partial<WorkbenchMessage> = {}): WorkbenchMessage {
  return workbenchMessage(id, { body, created_at: workbenchMoment('14:20'), media: workbenchMedia('audio'), ...fields })
}

function video(id: number, body = '[video]'): WorkbenchMessage {
  return workbenchMessage(id, { body, created_at: workbenchMoment('14:16'), media: workbenchMedia('video') })
}

function chat(page: Page) {
  return page.locator('.wb-conversation')
}

function thread(page: Page) {
  return chat(page).locator('.wb-thread')
}

function message(page: Page, index: number) {
  return thread(page).locator('.wb-msg').nth(index)
}

function element(page: Page, index: number) {
  return message(page, index).locator('audio, video')
}

function paused(page: Page, index: number): Promise<boolean> {
  return element(page, index).evaluate((each) => (each as HTMLMediaElement).paused)
}

function position(page: Page, index: number): Promise<number> {
  return element(page, index).evaluate((each) => (each as HTMLMediaElement).currentTime)
}

/** How many of those the page asked to play are playing, on the page or taken off it. */
function sounding(page: Page): Promise<number> {
  return page.evaluate(() => window.played.filter((each) => !each.paused).length)
}

/** The workbench opened on the chat with +60100000101, its first page `messages()` as each read asks. */
async function openChat(page: Page, backend: FakeBackend, messages: () => WorkbenchMessage[]) {
  backend.on('GET', `${CONVERSATIONS}/${CHAT}`, () => ({ status: 200, body: workbenchDetail(SUMMARY, messages()) }))
  await page.goto('/workbench')
  await page.locator('.wb-list li').filter({ hasText: '+60100000101' }).getByRole('button').click()
  await expect(thread(page)).toBeVisible()
}

test.beforeEach(async ({ page, backend }) => {
  await page.clock.setFixedTime(new Date(NOW))
  await page.addInitScript(() => {
    const played: HTMLMediaElement[] = []
    window.played = played
    const play = HTMLMediaElement.prototype.play
    HTMLMediaElement.prototype.play = function (this: HTMLMediaElement) {
      if (!played.includes(this)) played.push(this)
      return play.call(this)
    }
  })
  await page.setViewportSize({ width: 1280, height: 800 })
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('GET', CONVERSATIONS, WORKBENCH_LIST)
  backend.on('GET', CHANGES, workbenchChanges())
})

test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

// -- a voice message --------------------------------------------------------------

test('a voice message plays and pauses, its position dragged or moved by the keys, the time following', async ({
  page,
  backend,
}) => {
  backend.on('GET', mediaPath(701), () => sound(20))
  await openChat(page, backend, () => [voice(701, SPOKEN)])
  const bar = message(page, 0).locator('.wb-player')
  const clock = bar.locator('.wb-clock')
  const seek = bar.getByRole('slider', { name: EN.seek, exact: true })
  await expect(clock).toHaveText('0:00 / 0:20')
  await expect(seek).toBeEnabled()
  expect(Math.round((await seek.boundingBox())!.height)).toBe(44)
  await expect(bar.locator('audio')).toHaveAttribute('preload', 'metadata')
  expect(await paused(page, 0)).toBe(true)

  await bar.getByRole('button', { name: EN.play, exact: true }).click()
  const pause = bar.getByRole('button', { name: EN.pause, exact: true })
  await expect(pause).toBeVisible()
  await expect.poll(() => position(page, 0), { timeout: 10_000 }).toBeGreaterThan(1)
  await expect(clock).toHaveText(/^0:0[1-9] \/ 0:20$/)
  await pause.click()
  await expect(bar.getByRole('button', { name: EN.play, exact: true })).toBeVisible()
  expect(await paused(page, 0)).toBe(true)

  // The keys: Home, the arrows by 5 seconds, End.
  await seek.focus()
  await page.keyboard.press('Home')
  await expect(clock).toHaveText('0:00 / 0:20')
  await page.keyboard.press('ArrowRight')
  await expect(clock).toHaveText('0:05 / 0:20')
  await page.keyboard.press('ArrowRight')
  await expect(clock).toHaveText('0:10 / 0:20')
  await page.keyboard.press('ArrowLeft')
  await expect(clock).toHaveText('0:05 / 0:20')
  expect(Math.round(await position(page, 0))).toBe(5)
  await page.keyboard.press('End')
  await expect(clock).toHaveText('0:20 / 0:20')
  await page.keyboard.press('Home')
  await expect(clock).toHaveText('0:00 / 0:20')

  // The mouse: pressed in the middle, dragged to three quarters.
  const box = (await seek.boundingBox())!
  const y = box.y + box.height / 2
  await page.mouse.move(box.x + box.width / 2, y)
  await page.mouse.down()
  await expect(clock).toHaveText(/^0:(09|10) \/ 0:20$/)
  await page.mouse.move(box.x + box.width * 0.75, y, { steps: 5 })
  await page.mouse.up()
  await expect(clock).toHaveText(/^0:1[4-6] \/ 0:20$/)
  const there = await position(page, 0)
  expect(there).toBeGreaterThan(13.5)
  expect(there).toBeLessThan(17)
})

test('the length not read yet, or read as forever, is not written: only the time played', async ({ page, backend }) => {
  let release = () => {}
  const held = new Promise<void>((resolve) => {
    release = resolve
  })
  backend.on('GET', mediaPath(702), async () => {
    await held
    return sound(20)
  })
  backend.on('GET', mediaPath(703), () => sound(20))
  await openChat(page, backend, () => [voice(702), voice(703)])

  // Not read yet: 0:00 alone, and the position not to be moved.
  await expect(message(page, 0).locator('.wb-clock')).toHaveText('0:00')
  await expect(message(page, 0).getByRole('slider', { name: EN.seek, exact: true })).toBeDisabled()
  release()
  await expect(message(page, 0).locator('.wb-clock')).toHaveText('0:00 / 0:20')

  // Read as forever, as some OGG files are: as not read.
  await page.evaluate(() => {
    const audio = document.querySelectorAll('.wb-msg audio')[1] as HTMLAudioElement
    Object.defineProperty(audio, 'duration', { get: () => Number.POSITIVE_INFINITY })
    audio.dispatchEvent(new Event('durationchange'))
  })
  const clock = message(page, 1).locator('.wb-clock')
  await expect(clock).toHaveText('0:00')
  await expect(message(page, 1).getByRole('slider', { name: EN.seek, exact: true })).toBeDisabled()
  await message(page, 1).getByRole('button', { name: EN.play, exact: true }).click()
  await expect.poll(() => position(page, 1), { timeout: 10_000 }).toBeGreaterThan(1)
  await expect(clock).toHaveText(/^0:0[1-9]$/)
})

test('what was said under the bar; the customer’s with nothing said no_words, after its first minute; ours nothing', async ({
  page,
  backend,
}) => {
  for (const id of [711, 712, 713, 714]) backend.on('GET', mediaPath(id), () => sound(3))
  const justNow = new Date(Date.parse(NOW) - 57_000).toISOString()
  await openChat(page, backend, () => [
    voice(711),
    voice(712, SPOKEN),
    voice(713, '[voice]', { role: 'assistant', source: 'human' }),
    voice(714, '[voice]', { created_at: justNow }),
  ])
  await expect(thread(page).locator('.wb-player')).toHaveCount(4)
  await expect(message(page, 0).locator('.wb-transcript')).toHaveText(EN.no_words)
  await expect(message(page, 1).locator('.wb-transcript')).toHaveText(`${EN.words}${SPOKEN}`)
  await expect(message(page, 2).locator('.wb-transcript')).toHaveCount(0)
  // Under a minute old: nothing yet, and no_words once it is.
  await expect(message(page, 3).locator('.wb-transcript')).toHaveCount(0)
  await expect(message(page, 3).locator('.wb-transcript')).toHaveText(EN.no_words, { timeout: 10_000 })
  await expect(message(page, 2).locator('.wb-transcript')).toHaveCount(0)
})

// -- one at a time ----------------------------------------------------------------

test('one plays at a time, voice or video; the settings over the chat, or another chat opened, and nothing plays', async ({
  page,
  backend,
}) => {
  backend.on('GET', SESSION, () => ({ status: 200, body: { ...WORKBENCH_SESSION, role: 'supervisor' } }))
  backend.on('GET', '/api/workbench/settings', () => ({ status: 200, body: workbenchSettings() }))
  backend.on('GET', '/api/workbench/groups', () => ({ status: 200, body: { groups: WORKBENCH_GROUPS } }))
  backend.on('GET', `${CONVERSATIONS}/102`, () => ({ status: 200, body: workbenchDetail(WORKBENCH_ROWS[1], []) }))
  for (const id of [721, 722, 723]) backend.on('GET', mediaPath(id), () => sound(30))
  await openChat(page, backend, () => [voice(721), voice(722), video(723)])
  const playOf = (index: number) => message(page, index).getByRole('button', { name: EN.play, exact: true })

  await playOf(0).click()
  await expect.poll(() => paused(page, 0)).toBe(false)
  await playOf(1).click()
  await expect.poll(() => paused(page, 1)).toBe(false)
  expect(await paused(page, 0)).toBe(true)
  await expect(playOf(0)).toBeVisible()

  // A video stops the voice message, and a voice message the video.
  await playOf(2).click()
  await expect.poll(() => paused(page, 2)).toBe(false)
  expect(await paused(page, 1)).toBe(true)
  await playOf(0).click()
  await expect.poll(() => paused(page, 0)).toBe(false)
  expect(await paused(page, 2)).toBe(true)
  expect(await sounding(page)).toBe(1)

  // The settings over the chat: nothing plays, and back, the chat is as it was.
  await page.getByRole('button', { name: WORKBENCH_SETTINGS_TEXT.en.set, exact: true }).click()
  await expect.poll(() => sounding(page)).toBe(0)
  await page.locator('.wb-pages').getByRole('button', { name: WORKBENCH_TEXT.en.inbox, exact: true }).click()
  await expect(thread(page).locator('.wb-player')).toHaveCount(2)
  expect(await sounding(page)).toBe(0)

  // Another chat opened: nothing plays.
  await playOf(1).click()
  await expect.poll(() => sounding(page)).toBe(1)
  await page.locator('.wb-list li').filter({ hasText: '+60100000102' }).getByRole('button').click()
  await expect(thread(page).locator('.wb-player')).toHaveCount(0)
  await expect.poll(() => sounding(page)).toBe(0)
})

// -- a video ---------------------------------------------------------------------------

test('a video waits in its box with Play and its length, reading only what tells it; pressed, it plays there with the browser’s controls', async ({
  page,
  backend,
}) => {
  backend.on('GET', mediaPath(731), () => sound(20))
  await openChat(page, backend, () => [video(731, '[video] Is this the lobby? It looks lovely.')])
  const box = message(page, 0).locator('.wb-clip')
  const clip = box.locator('video')
  await expect(box.locator('.wb-length')).toHaveText('0:20')
  await expect(clip).toHaveAttribute('preload', 'metadata')
  await expect(clip).not.toHaveAttribute('autoplay')
  await expect(clip).not.toHaveAttribute('controls')
  await expect(clip).toHaveCSS('object-fit', 'cover')
  await expect(message(page, 0).locator('.wb-caption')).toHaveText('Is this the lobby? It looks lovely.')
  const before = (await box.boundingBox())!
  expect([Math.round(before.width), Math.round(before.height)]).toEqual([264, 198])
  expect(await paused(page, 0)).toBe(true)
  // Nothing played: only parts asked for, as the element asks to learn the length.
  expect(originalCalls(backend, 731).length).toBeGreaterThan(0)
  expect(originalCalls(backend, 731).every((call) => call.startsWith('range bytes='))).toBe(true)
  expect(await page.evaluate(() => window.played.length)).toBe(0)

  await box.getByRole('button', { name: EN.play, exact: true }).click()
  await expect.poll(() => paused(page, 0)).toBe(false)
  await expect(clip).toHaveAttribute('controls', '')
  await expect(clip).toHaveCSS('object-fit', 'contain')
  await expect(box.getByRole('button', { name: EN.play, exact: true })).toHaveCount(0)
  await expect(box.locator('.wb-length')).toHaveCount(0)
  const after = (await box.boundingBox())!
  expect([Math.round(after.width), Math.round(after.height)]).toEqual([264, 198])
})

// -- not played -------------------------------------------------------------------------

test('one the browser cannot play is cant_play with Download, what was said kept; one not loaded is not_loaded with Try again', async ({
  page,
  backend,
}) => {
  let online = false
  backend.on('GET', mediaPath(741), () => GARBLED)
  backend.on('GET', mediaPath(742), () => GARBLED)
  backend.on('GET', mediaPath(743), () => (online ? sound(3) : { offline: true }))
  await openChat(page, backend, () => [
    voice(741, SPOKEN),
    video(742, '[video] The lobby'),
    voice(743, 'Is nine too late?'),
  ])

  // There, and not played: asked once whether it is there, then cant_play.
  await expect(message(page, 0).locator('.wb-facts strong')).toHaveText(EN.voice)
  await expect(message(page, 0).locator('.wb-facts span')).toHaveText(EN.cant_play)
  await expect(message(page, 0).locator('.wb-transcript')).toHaveText(`${EN.words}${SPOKEN}`)
  await expect(message(page, 0).locator('.wb-player')).toHaveCount(0)
  expect(originalCalls(backend, 741)).toContain('range bytes=0-0')
  await expect(message(page, 1).locator('.wb-facts strong')).toHaveText(EN.video)
  await expect(message(page, 1).locator('.wb-facts span')).toHaveText(EN.cant_play)
  await expect(message(page, 1).locator('.wb-caption')).toHaveText('The lobby')
  const download = page.waitForEvent('download')
  await message(page, 0).getByRole('button', { name: EN.download, exact: true }).click()
  expect(new URL((await download).url()).search).toBe('?download=1')

  // Not read at all: not_loaded, what was said kept, and Try again loads it anew.
  await expect(message(page, 2).locator('.wb-facts span')).toHaveText(EN.not_loaded)
  await expect(message(page, 2).locator('.wb-transcript')).toHaveText(`${EN.words}Is nine too late?`)
  online = true
  await message(page, 2).getByRole('button', { name: RETRY, exact: true }).click()
  await expect(message(page, 2).locator('.wb-clock')).toHaveText('0:00 / 0:03')
  await expect(message(page, 2).locator('.wb-transcript')).toHaveText(`${EN.words}Is nine too late?`)
})

// -- read again ---------------------------------------------------------------------------

test('playing while a message comes and the chat is read again: it goes on, from where it was, the same element', async ({
  page,
  backend,
}) => {
  let more = false
  backend.on('GET', mediaPath(751), () => sound(60))
  backend.on('GET', CHANGES, () => ({
    status: 200,
    body: workbenchChanges({ conversations: more ? [{ ...SUMMARY, updated_at: workbenchMoment('15:01') }] : [] }),
  }))
  await openChat(page, backend, () =>
    more
      ? [voice(751, SPOKEN), workbenchMessage(752, { body: 'Are you there?', created_at: workbenchMoment('14:59') })]
      : [voice(751)],
  )
  await message(page, 0).getByRole('button', { name: EN.play, exact: true }).click()
  await expect.poll(() => position(page, 0), { timeout: 10_000 }).toBeGreaterThan(1)
  await element(page, 0).evaluate((each) => each.setAttribute('data-test-mark', 'still me'))
  const before = await position(page, 0)

  more = true
  await expect(chat(page).locator('.wb-live p')).toHaveText(['Are you there? 2:59 pm'], { timeout: 15_000 })
  await expect(message(page, 0).locator('.wb-transcript')).toHaveText(`${EN.words}${SPOKEN}`, { timeout: 15_000 })
  await expect(element(page, 0)).toHaveAttribute('data-test-mark', 'still me')
  expect(await paused(page, 0)).toBe(false)
  expect(await position(page, 0)).toBeGreaterThanOrEqual(before)
  await expect(message(page, 0).getByRole('button', { name: EN.pause, exact: true })).toBeVisible()
})

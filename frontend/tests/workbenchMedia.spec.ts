import { readFileSync } from 'node:fs'
import type { Page, Request } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import { WORKBENCH_MEDIA_TEXT } from '../src/i18n/workbenchMedia'
import type { WorkbenchMessage } from '../src/workbenchApi'
import {
  WORKBENCH_LIST,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchChanges,
  workbenchDetail,
  workbenchMedia,
  workbenchMessage,
  workbenchMoment,
  workbenchSound,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// A message's original in a conversation (CHAT-TASK-150), held to the boards
// media-desktop, media-phone, media-kinds, media-view, media-states and
// media-trouble and their Chinese ones, the rules in the README's last
// section, and the words to COPY-MEDIA.md: a photo and its dialog, a sticker, a
// file and its download, the cards of an original not to be seen, one that did
// not load and Try again, and what a screen reader is told. Playing a voice
// message or a video is CHAT-TASK-151's, in workbenchPlayer.spec.ts; here they
// are only there.

const SESSION = '/api/workbench/session'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
const CHAT = 101
const SUMMARY = WORKBENCH_ROWS[0]
const NOW = workbenchMoment('15:00')
const EN = WORKBENCH_MEDIA_TEXT.en
const ZH = WORKBENCH_MEDIA_TEXT.zh
const RETRY = WORKBENCH_TEXT.en.retry
const CLOSE = WORKBENCH_INBOX_TEXT.en.close

const SIGNED_IN: Reply = { status: 200, body: WORKBENCH_SESSION }
const NOT_FOUND: Reply = { status: 404, body: { detail: 'not_found' } }
const BROKEN: Reply = { status: 500, body: { detail: 'internal_error' } }

// Drawn here, not a photo of anything.
const PICTURE = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="30"><rect width="40" height="30" fill="#7a8"/></svg>'
const PHOTO: Reply = { status: 200, bytes: PICTURE, type: 'image/svg+xml' }
const PDF: Reply = { status: 200, bytes: '%PDF-1.4 made up', type: 'application/pdf' }
const SOUND: Reply = { status: 200, bytes: workbenchSound(3), type: 'audio/wav' }

const CHAIR = 'This is the chair. Will it fit through the bathroom door?'
const SPOKEN = 'Oh, and we’ll only get in around nine. Is that too late?'

/** A file in the repository, by its path from the root. */
function repo(path: string): string {
  return readFileSync(new URL(`../../${path}`, import.meta.url), 'utf8')
}

/** The light theme's --wb-* variables in colors.css. */
function light(): Record<string, string> {
  const bare = repo('docs/design/workbench/colors.css').replace(/\/\*[\s\S]*?\*\//g, '')
  const block = /:root\[data-wb-theme='light'\]\s*\{([^}]*)\}/.exec(bare)![1]
  return Object.fromEntries([...block.matchAll(/(--wb-[\w-]+)\s*:\s*([^;]+);/g)].map(([, name, value]) => [name, value.trim()]))
}

const LIGHT = light()

/** `#rrggbb` as the browser reports a computed colour. */
function rgb(hex: string): string {
  const n = Number.parseInt(hex.slice(1), 16)
  return `rgb(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255})`
}

/** The table in COPY-MEDIA.md, by language. */
function copyTable(): { en: Record<string, string>; zh: Record<string, string> } {
  const en: Record<string, string> = {}
  const zh: Record<string, string> = {}
  for (const line of repo('docs/design/workbench/COPY-MEDIA.md').split(/\r?\n/)) {
    const key = /^\|\s*`(\w+)`\s*\|/.exec(line)?.[1]
    if (key === undefined) continue
    const cells = line.split('|').map((cell) => cell.trim())
    en[key] = cells[3]
    zh[key] = cells[4]
  }
  return { en, zh }
}

function mediaPath(message: number): string {
  return `${CONVERSATIONS}/${CHAT}/messages/${message}/media`
}

/** The requests made for an original, as `range` for the check of its first byte or `whole` for the image or file. */
function originalCalls(backend: FakeBackend, message: number): string[] {
  return backend.calls
    .filter((call) => call.method === 'GET' && call.path === mediaPath(message))
    .map((call) => (call.headers.range === undefined ? 'whole' : `range ${call.headers.range}`))
}

function asked(request: Request): 'range' | 'whole' {
  return request.headers().range === undefined ? 'whole' : 'range'
}

/** The board media-desktop's chat: the customer's photo with its caption, voice message with what it said, and a PDF. */
function boardMessages(): WorkbenchMessage[] {
  return [
    workbenchMessage(601, { body: `[photo] ${CHAIR}`, created_at: workbenchMoment('14:19'), media: workbenchMedia('image') }),
    workbenchMessage(602, {
      body: SPOKEN,
      created_at: workbenchMoment('14:20'),
      media: workbenchMedia('audio', { bytes: 18_000 }),
    }),
    workbenchMessage(603, {
      body: '[document] access-needs.pdf',
      created_at: workbenchMoment('14:21'),
      media: workbenchMedia('document', { filename: 'access-needs.pdf', bytes: 240 * 1024 }),
    }),
  ]
}

function chat(page: Page) {
  return page.locator('.wb-conversation')
}

function thread(page: Page) {
  return chat(page).locator('.wb-thread')
}

/** The message at `index`, top to bottom. */
function message(page: Page, index: number) {
  return thread(page).locator('.wb-msg').nth(index)
}

function atBottom(page: Page): Promise<boolean> {
  return thread(page).evaluate((element) => Math.abs(element.scrollHeight - element.clientHeight - element.scrollTop) <= 1)
}

/** Neither the document nor the page's own box scrolls sideways. */
async function fitsAcross(page: Page) {
  const widths = await page.evaluate(() => {
    const root = document.querySelector('.wb-page')
    const doc = document.documentElement
    return { doc: [doc.scrollWidth, doc.clientWidth], root: root ? [root.scrollWidth, root.clientWidth] : null }
  })
  expect(widths.root).not.toBeNull()
  expect(widths.doc[0]).toBeLessThanOrEqual(widths.doc[1])
  expect(widths.root![0]).toBeLessThanOrEqual(widths.root![1])
}

/** The workbench opened on the chat with +60100000101, its first page `messages()` as each read asks. */
async function openChat(page: Page, backend: FakeBackend, messages: () => WorkbenchMessage[]) {
  backend.on('GET', `${CONVERSATIONS}/${CHAT}`, () => ({ status: 200, body: workbenchDetail(SUMMARY, messages()) }))
  await page.goto('/workbench')
  await page.locator('.wb-list li').filter({ hasText: '+60100000101' }).getByRole('button').click()
  await expect(thread(page)).toBeVisible()
}

/** The images in the chat that have been drawn, by how many. */
function drawnImages(page: Page): Promise<number> {
  return thread(page).evaluate((element) =>
    [...element.querySelectorAll('img')].filter((image) => image.complete && image.naturalWidth > 0).length,
  )
}

test.beforeEach(async ({ page, backend }) => {
  await page.clock.setFixedTime(new Date(NOW))
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('GET', CONVERSATIONS, WORKBENCH_LIST)
  backend.on('GET', CHANGES, workbenchChanges())
  // The voice messages played in place read what tells their length as they show.
  for (const id of [602, 653]) backend.on('GET', mediaPath(id), () => SOUND)
})

test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

// -- the words ----------------------------------------------------------------

test('the media words are COPY-MEDIA.md, key for key and letter for letter', () => {
  const table = copyTable()
  expect(Object.keys(table.en).length).toBe(20)
  expect(WORKBENCH_MEDIA_TEXT.en).toEqual(table.en)
  expect(WORKBENCH_MEDIA_TEXT.zh).toEqual(table.zh)
})

// -- as before ----------------------------------------------------------------

test('a message without an original, or one of a kind or status not known, is its words as before, the marker too', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  const unknown = [
    { ...workbenchMessage(612, { body: '[photo] Here it is' }), media: { ...workbenchMedia('image'), kind: 'location' } },
    { ...workbenchMessage(613, { body: '[document] menu.pdf' }), media: { ...workbenchMedia('document'), status: 'deleted' } },
  ] as unknown as WorkbenchMessage[]
  await openChat(page, backend, () => [
    workbenchMessage(610, { body: '[photo] As it always was' }),
    workbenchMessage(611, { body: '[voice]', media: null }),
    ...unknown,
  ])
  await expect(thread(page).locator('.wb-bubble')).toHaveText([
    '[photo] As it always was',
    '[voice]',
    '[photo] Here it is',
    '[document] menu.pdf',
  ])
  await expect(thread(page).locator('.wb-bubble-media, .wb-file, .wb-shot, img')).toHaveCount(0)
  expect(backend.calls.filter((call) => call.path.endsWith('/media'))).toEqual([])
})

// -- a photo, a voice message, a file -------------------------------------------

test('from 1000 pixels: the photo a fixed box and its caption, no marker; opened whole, Esc and Close shut it, the focus back', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  backend.on('GET', mediaPath(601), () => PHOTO)
  await openChat(page, backend, boardMessages)

  const shot = message(page, 0).getByRole('button', { name: EN.open_photo, exact: true })
  await expect(shot).toBeVisible()
  const box = (await shot.boundingBox())!
  expect(Math.round(box.width)).toBe(264)
  expect(Math.round(box.height)).toBe(198)
  await expect(shot.locator('img')).toHaveAttribute('alt', '')
  await expect(message(page, 0).locator('.wb-caption')).toHaveText(CHAIR)
  await expect(message(page, 0).locator('.wb-by')).toHaveText('2:19 pm')
  await expect(thread(page)).not.toContainText('[photo]')
  await expect(thread(page)).not.toContainText('[document]')
  await expect.poll(() => drawnImages(page)).toBe(1)

  // The voice message: played in place, what it said under it.
  await expect(message(page, 1).getByRole('button', { name: EN.play, exact: true })).toBeVisible()
  await expect(message(page, 1).locator('.wb-transcript')).toHaveText(`${EN.words}${SPOKEN}`)

  // The file: its name, type and size, and the customer's warning under the card.
  const file = message(page, 2).getByRole('button', { name: `${EN.download} access-needs.pdf`, exact: true })
  await expect(file.locator('.wb-facts strong')).toHaveText('access-needs.pdf')
  await expect(file.locator('.wb-facts span')).toHaveText('PDF · 240 KB')
  await expect(message(page, 2).locator('.wb-media-note')).toHaveText(EN.from_customer)
  await expect(message(page, 2).locator('.wb-media-note')).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))
  await expect(message(page, 2).locator('.wb-caption')).toHaveCount(0)

  await shot.click()
  const viewer = page.getByRole('dialog', { name: `${EN.photo} · 2:19 pm`, exact: true })
  await expect(viewer).toBeVisible()
  await expect(viewer.getByRole('img', { name: CHAIR, exact: true })).toBeVisible()
  await expect(viewer.locator('.wb-viewer-caption')).toHaveText(CHAIR)
  await expect(viewer.getByRole('button', { name: EN.download, exact: true })).toBeVisible()
  expect(Math.round((await viewer.boundingBox())!.width)).toBe(900)
  await page.keyboard.press('Escape')
  await expect(viewer).toHaveCount(0)
  await expect(shot).toBeFocused()

  await shot.click()
  await expect(viewer).toBeVisible()
  await viewer.getByRole('button', { name: CLOSE, exact: true }).click()
  await expect(viewer).toHaveCount(0)
  await expect(shot).toBeFocused()
  // Nothing asked whether it was there: it loaded.
  expect(originalCalls(backend, 601).every((call) => call === 'whole')).toBe(true)
})

test('narrower than 1000 pixels: the photo opens over the whole screen, Esc shuts it, and nothing scrolls sideways', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  backend.on('GET', mediaPath(601), () => PHOTO)
  await openChat(page, backend, boardMessages)

  const shot = message(page, 0).getByRole('button', { name: EN.open_photo, exact: true })
  await expect(shot).toBeVisible()
  expect(Math.round((await shot.boundingBox())!.height)).toBe(198)
  await fitsAcross(page)

  await shot.click()
  const viewer = page.getByRole('dialog', { name: `${EN.photo} · 2:19 pm`, exact: true })
  await expect(viewer).toBeVisible()
  const box = (await viewer.boundingBox())!
  expect(Math.round(box.x)).toBe(0)
  expect(Math.round(box.y)).toBe(0)
  expect(Math.round(box.width)).toBe(390)
  expect(Math.round(box.height)).toBe(844)
  await page.keyboard.press('Escape')
  await expect(viewer).toHaveCount(0)
  await expect(shot).toBeFocused()
})

test('in Chinese, on a phone: the kinds, the file’s button and warning, and the photo’s title', async ({ page, backend }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.addInitScript(() => window.localStorage.setItem('workbench_lang', 'zh'))
  backend.on('GET', mediaPath(601), () => PHOTO)
  await openChat(page, backend, boardMessages)

  await expect(message(page, 1).getByRole('button', { name: ZH.play, exact: true })).toBeVisible()
  await expect(message(page, 1).locator('.wb-transcript small')).toHaveText(ZH.words)
  await expect(message(page, 2).getByRole('button', { name: `${ZH.download} access-needs.pdf`, exact: true })).toBeVisible()
  await expect(message(page, 2).locator('.wb-media-note')).toHaveText(ZH.from_customer)
  await message(page, 0).getByRole('button', { name: ZH.open_photo, exact: true }).click()
  const viewer = page.getByRole('dialog', { name: `${ZH.photo} · 下午 2:19`, exact: true })
  await expect(viewer).toBeVisible()
  await expect(viewer.getByRole('button', { name: ZH.download, exact: true })).toBeVisible()
  await expect(viewer.getByRole('button', { name: WORKBENCH_INBOX_TEXT.zh.close, exact: true })).toBeVisible()
})

test('the kinds: our file without the warning, a long name cut short and whole in its title, sizes, and what is shown as a file', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const long = `${'quotation-for-the-sea-view-double-room-'.repeat(3)}2026.pdf`
  backend.on('GET', mediaPath(625), () => PHOTO)
  backend.on('GET', mediaPath(626), () => PHOTO)
  await openChat(page, backend, () => [
    workbenchMessage(620, {
      role: 'assistant',
      body: '[document] sea-view-double.pdf',
      media: workbenchMedia('document', { filename: 'sea-view-double.pdf', bytes: 1_153_434 }),
    }),
    workbenchMessage(621, { body: `[document] ${long} Here you go`, media: workbenchMedia('document', { filename: long, bytes: 100 }) }),
    workbenchMessage(622, { body: '[document] notes', media: workbenchMedia('document', { filename: 'notes', bytes: 1500 }) }),
    workbenchMessage(623, { body: '[document]', media: workbenchMedia('document', { bytes: 1_048_576 }) }),
    workbenchMessage(624, { body: '[photo] Not a picture', media: workbenchMedia('image', { inline: false, bytes: 2_000_000 }) }),
    workbenchMessage(625, {
      role: 'assistant',
      source: 'human',
      body: '[photo] Here’s the ramp at the side entrance.',
      media: workbenchMedia('image'),
    }),
    workbenchMessage(626, { body: '[sticker]', media: workbenchMedia('sticker') }),
    workbenchMessage(627, { body: '[sticker]', media: workbenchMedia('sticker', { inline: false, bytes: 30_000 }) }),
    workbenchMessage(628, { body: '[document] menu.pdf', media: workbenchMedia('document', { filename: 'menu.pdf' }) }),
  ])

  // The AI's: no warning, a size of a megabyte and more to one place.
  await expect(message(page, 0).locator('.wb-facts span')).toHaveText('PDF · 1.1 MB')
  await expect(message(page, 0).locator('.wb-media-note')).toHaveCount(0)
  // A long name cut short, whole in its title; the caption after the file name, the name not in it.
  const name = message(page, 1).locator('.wb-facts strong')
  await expect(name).toHaveText(long)
  await expect(name).toHaveAttribute('title', long)
  expect(await name.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true)
  await expect(message(page, 1).locator('.wb-facts span')).toHaveText('PDF · 1 KB')
  await expect(message(page, 1).locator('.wb-caption')).toHaveText('Here you go')
  await expect(message(page, 1).locator('.wb-media-note')).toHaveText(EN.from_customer)
  // No suffix, no name, no size.
  await expect(message(page, 2).locator('.wb-facts')).toHaveText(`notes${EN.file} · 2 KB`)
  await expect(message(page, 3).locator('.wb-facts')).toHaveText(`${EN.file}${EN.file} · 1.0 MB`)
  await expect(message(page, 8).locator('.wb-facts')).toHaveText('menu.pdfPDF')
  // A photo not shown in place is a file, named its kind, with its size alone.
  await expect(message(page, 4).getByRole('button', { name: `${EN.download} ${EN.photo}`, exact: true })).toBeVisible()
  await expect(message(page, 4).locator('.wb-facts')).toHaveText(`${EN.photo}1.9 MB`)
  await expect(message(page, 4).locator('.wb-caption')).toHaveText('Not a picture')
  await expect(message(page, 4).locator('.wb-shot')).toHaveCount(0)
  // A colleague's photo from the phone, ours: no warning anywhere near it.
  await expect(message(page, 5).getByRole('button', { name: EN.open_photo, exact: true })).toBeVisible()
  await expect(message(page, 5).locator('.wb-by')).toHaveText(`${WORKBENCH_INBOX_TEXT.en.by_phone} · 2:09 pm`)
  // A sticker: 128 pixels square, its kind its name, no bubble; one not shown in place is a file.
  const sticker = message(page, 6).locator('img.wb-sticker')
  await expect(sticker).toHaveAttribute('alt', EN.sticker)
  const square = (await sticker.boundingBox())!
  expect([Math.round(square.width), Math.round(square.height)]).toEqual([128, 128])
  await expect(message(page, 6).locator('.wb-bubble')).toHaveCount(0)
  await expect(message(page, 7).locator('.wb-facts')).toHaveText(`${EN.sticker}30 KB`)
  await expect.poll(() => drawnImages(page)).toBe(2)
  await fitsAcross(page)
})

test('a file is asked for once before it downloads from download=1; not there, not_loaded and Try again, which asks again', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  let there = true
  backend.on('GET', mediaPath(603), (request) => (asked(request) === 'range' && !there ? NOT_FOUND : PDF))
  backend.on('GET', mediaPath(601), () => PHOTO)
  const downloads: string[] = []
  page.on('download', (download) => downloads.push(download.url()))
  await openChat(page, backend, boardMessages)

  const file = message(page, 2).getByRole('button', { name: `${EN.download} access-needs.pdf`, exact: true })
  const first = page.waitForEvent('download')
  await file.click()
  expect(new URL((await first).url()).pathname + new URL((await first).url()).search).toBe(`${mediaPath(603)}?download=1`)
  expect(originalCalls(backend, 603)[0]).toBe('range bytes=0-0')

  there = false
  await file.click()
  await expect(message(page, 2).locator('.wb-facts span')).toHaveText(EN.not_loaded)
  await expect(message(page, 2).getByRole('button', { name: `${EN.download} access-needs.pdf` })).toHaveCount(0)
  await expect(message(page, 2).locator('.wb-media-note')).toHaveText(EN.from_customer)
  expect(downloads).toHaveLength(1)

  there = true
  const again = page.waitForEvent('download')
  await message(page, 2).getByRole('button', { name: RETRY, exact: true }).click()
  expect(new URL((await again).url()).search).toBe('?download=1')
  await expect(message(page, 2).getByRole('button', { name: `${EN.download} access-needs.pdf`, exact: true })).toBeVisible()
  expect(originalCalls(backend, 603).filter((call) => call.startsWith('range'))).toEqual([
    'range bytes=0-0',
    'range bytes=0-0',
    'range bytes=0-0',
  ])
})

// -- not to be seen -------------------------------------------------------------

test('the four cards of an original not to be seen: their words in grey, the caption and what was said kept, nothing to press', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await openChat(page, backend, () => [
    workbenchMessage(631, {
      body: '[document] booking-2024.pdf',
      media: workbenchMedia('document', { filename: 'booking-2024.pdf', bytes: 52_000, status: 'expired' }),
    }),
    workbenchMessage(632, { body: '[video]', media: workbenchMedia('video', { status: 'too_large' }) }),
    workbenchMessage(633, { body: 'There’ll be three of us.', media: workbenchMedia('audio', { status: 'failed' }) }),
    workbenchMessage(634, { body: '[photo] This is the chair.', media: workbenchMedia('image', { status: 'pending' }) }),
    workbenchMessage(635, { role: 'assistant', body: '[photo]', media: workbenchMedia('image', { status: 'failed' }) }),
  ])
  const cards = thread(page).locator('.wb-file')
  await expect(cards.locator('strong')).toHaveText(['booking-2024.pdf', EN.video, EN.voice, EN.photo, EN.photo])
  await expect(cards.locator('.wb-facts span')).toHaveText([EN.gone_file, EN.too_big, EN.missed, EN.getting, EN.missed_ours])
  await expect(cards.locator('.wb-facts span').first()).toHaveCSS('color', rgb(LIGHT['--wb-dim']))
  await expect(message(page, 2).locator('.wb-transcript')).toHaveText(`${EN.words}There’ll be three of us.`)
  await expect(message(page, 3).locator('.wb-caption')).toHaveText('This is the chair.')
  await expect(message(page, 3).locator('.wb-file-icon-coming')).toHaveCount(1)
  await expect(message(page, 4).locator('.wb-caption')).toHaveCount(0)
  await expect(thread(page).locator('.wb-msg button, .wb-msg img')).toHaveCount(0)
  await expect(thread(page).locator('.wb-media-note')).toHaveCount(0)
  expect(backend.calls.filter((call) => call.path.endsWith('/media'))).toEqual([])
})

test('come in from WhatsApp, the photo shows without a reload: at the bottom stays there, open stays open, reading further up stays put', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  const stored = new Set<number>()
  let changed = 0
  for (const id of [641, 642, 643]) backend.on('GET', mediaPath(id), () => PHOTO)
  backend.on('GET', CHANGES, () => ({
    status: 200,
    body: workbenchChanges({
      conversations: changed === 0 ? [] : [{ ...SUMMARY, updated_at: workbenchMoment(`15:0${changed}`) }],
    }),
  }))
  const pendingOrNot = (id: number, caption: string) =>
    workbenchMessage(id, {
      body: `[photo] ${caption}`,
      created_at: workbenchMoment('14:30'),
      media: workbenchMedia('image', { status: stored.has(id) ? 'stored' : 'pending' }),
    })
  await openChat(page, backend, () => [
    ...Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 1)),
    pendingOrNot(641, 'The chair'),
    pendingOrNot(642, 'The door'),
    pendingOrNot(643, 'The ramp'),
  ])
  const last = thread(page).locator('.wb-msg').last()
  await expect(last.locator('.wb-facts span')).toHaveText(EN.getting)
  expect(await atBottom(page)).toBe(true)

  // At the bottom: the last one comes, and the chat is still at the bottom.
  stored.add(643)
  changed = 1
  await expect(last.getByRole('button', { name: EN.open_photo, exact: true })).toBeVisible({ timeout: 10_000 })
  await expect.poll(() => atBottom(page)).toBe(true)

  // A photo open stays open while another comes.
  await last.getByRole('button', { name: EN.open_photo, exact: true }).click()
  const viewer = page.getByRole('dialog', { name: `${EN.photo} · 2:30 pm`, exact: true })
  await expect(viewer).toBeVisible()
  stored.add(642)
  changed = 2
  await expect(thread(page).locator('.wb-msg').nth(31).locator('.wb-shot')).toHaveCount(1, { timeout: 10_000 })
  await expect(viewer).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(viewer).toHaveCount(0)

  // Reading further up: where they were.
  await thread(page).evaluate((element) => {
    element.scrollTop = 0
  })
  stored.add(641)
  changed = 3
  await expect(thread(page).locator('.wb-msg').nth(30).locator('.wb-shot')).toHaveCount(1, { timeout: 10_000 })
  expect(await thread(page).evaluate((element) => element.scrollTop)).toBe(0)
  // None of them was said as a new message.
  await expect(chat(page).locator('.wb-live p')).toHaveCount(0)
})

test('a screen reader is told the kind and the caption or what was said, and when, never the marker', async ({ page, backend }) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  let more = false
  backend.on('GET', mediaPath(652), () => PHOTO)
  backend.on('GET', CHANGES, () => ({
    status: 200,
    body: workbenchChanges({ conversations: more ? [{ ...SUMMARY, updated_at: workbenchMoment('15:01') }] : [] }),
  }))
  await openChat(page, backend, () => [
    workbenchMessage(651, { body: 'Hello' }),
    ...(more
      ? [
          workbenchMessage(652, { body: '[photo] Here’s the ramp', created_at: workbenchMoment('14:30'), media: workbenchMedia('image') }),
          workbenchMessage(653, { body: '[voice]', created_at: workbenchMoment('14:31'), media: workbenchMedia('audio') }),
          workbenchMessage(654, {
            body: 'Is nine too late?',
            created_at: workbenchMoment('14:32'),
            media: workbenchMedia('audio', { status: 'pending' }),
          }),
          workbenchMessage(655, {
            body: '[document] a.pdf',
            created_at: workbenchMoment('14:33'),
            media: workbenchMedia('document', { filename: 'a.pdf' }),
          }),
          workbenchMessage(656, { body: '[photo] Not an original', created_at: workbenchMoment('14:34') }),
        ]
      : []),
  ])
  more = true
  const said = chat(page).locator('.wb-live p')
  await expect(said).toHaveText(
    [
      `${EN.photo} Here’s the ramp 2:30 pm`,
      `${EN.voice} 2:31 pm`,
      `${EN.voice} Is nine too late? 2:32 pm`,
      `${EN.file} 2:33 pm`,
      '[photo] Not an original 2:34 pm',
    ],
    { timeout: 10_000 },
  )
})

// -- not loaded -------------------------------------------------------------------

test('a photo that does not load: asked whether it is there, then not_loaded and Try again, which loads that one alone', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  let loads = 0
  backend.on('GET', mediaPath(661), (request) => {
    if (asked(request) === 'range') return PHOTO
    loads += 1
    return loads === 1 ? BROKEN : PHOTO
  })
  backend.on('GET', mediaPath(662), () => PHOTO)
  await openChat(page, backend, () => [
    workbenchMessage(661, { body: '[photo] This is the chair.', media: workbenchMedia('image') }),
    workbenchMessage(662, { body: '[photo]', media: workbenchMedia('image') }),
  ])

  await expect(message(page, 0).locator('.wb-facts strong')).toHaveText(EN.photo)
  await expect(message(page, 0).locator('.wb-facts span')).toHaveText(EN.not_loaded)
  await expect(message(page, 0).locator('.wb-caption')).toHaveText('This is the chair.')
  expect(originalCalls(backend, 661)).toEqual(['whole', 'range bytes=0-0'])
  await expect.poll(() => drawnImages(page)).toBe(1)
  const before = originalCalls(backend, 662).length

  await message(page, 0).getByRole('button', { name: RETRY, exact: true }).click()
  await expect(message(page, 0).getByRole('button', { name: EN.open_photo, exact: true })).toBeVisible()
  await expect.poll(() => drawnImages(page)).toBe(2)
  expect(originalCalls(backend, 661)).toEqual(['whole', 'range bytes=0-0', 'whole'])
  expect(originalCalls(backend, 662)).toHaveLength(before)
})

test('a photo that does not load because the session ended is the page’s: signed out, nothing said of the photo', async ({
  page,
  backend,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  backend.on('GET', mediaPath(671), (request) =>
    asked(request) === 'range' ? { status: 401, body: { detail: 'not_authenticated' } } : BROKEN,
  )
  await openChat(page, backend, () => [workbenchMessage(671, { body: '[photo]', media: workbenchMedia('image') })])
  await expect(page.locator('.wb-conversation')).toHaveCount(0)
  await expect(page.getByText(EN.not_loaded)).toHaveCount(0)
  expect(originalCalls(backend, 671)).toEqual(['whole', 'range bytes=0-0'])
})

// -- the themes and the widths ------------------------------------------------------

for (const theme of ['light', 'dark']) {
  for (const width of [390, 1280]) {
    test(`${theme}, ${width} pixels wide: every kind and card fits across, nothing scrolls sideways`, async ({ page, backend }) => {
      await page.setViewportSize({ width, height: 844 })
      await page.addInitScript((chosen) => window.localStorage.setItem('workbench_theme', chosen), theme)
      for (const id of [601, 681]) backend.on('GET', mediaPath(id), () => PHOTO)
      await openChat(page, backend, () => [
        ...boardMessages(),
        workbenchMessage(681, { body: '[sticker]', media: workbenchMedia('sticker') }),
        workbenchMessage(682, {
          role: 'assistant',
          body: `[document] ${'x'.repeat(120)}.pdf`,
          media: workbenchMedia('document', { filename: `${'x'.repeat(120)}.pdf`, bytes: 5_000_000 }),
        }),
        workbenchMessage(683, { body: `[photo] ${'y'.repeat(300)}`, media: workbenchMedia('image', { status: 'expired' }) }),
        workbenchMessage(684, { body: '[video]', media: workbenchMedia('video', { status: 'pending' }) }),
      ])
      await expect(page.locator('html')).toHaveAttribute('data-wb-theme', theme)
      await expect(thread(page).locator('.wb-file')).toHaveCount(4)
      await expect(thread(page).locator('.wb-player')).toHaveCount(1)
      await expect.poll(() => drawnImages(page)).toBe(2)
      await fitsAcross(page)
      const across = await thread(page).evaluate((element) => [element.scrollWidth, element.clientWidth])
      expect(across[0]).toBeLessThanOrEqual(across[1])
    })
  }
}

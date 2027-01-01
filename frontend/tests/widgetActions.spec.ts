import type { Frame, Locator, Page } from '@playwright/test'
import {
  CONFIG,
  DESKTOP,
  HOST,
  LANGS,
  PHONE,
  SUMMARY,
  WORDS,
  active,
  ask,
  box,
  design,
  echo,
  expect,
  opened,
  parts,
  setUp,
  test,
  type Card,
  type Chatbot,
  type Failure,
  type Lang,
  type Parts,
  type Sites,
} from './widget'

// The window's confirmation cards (CHAT-TASK-220): DESIGN_INTEGRATION.md
// sections 7, 9 and 15.21, and the README's "确认卡与会员身份" of
// docs/design/web-chat/: each status drawn as its action- board, read from
// disk and set beside the window; the words COPY.md's. What comes of a press
// not answered with a card is 15.21's "220 单独在的时候"; asking GET /actions,
// the ten minutes and /seen are not here, and the made-up Chatbot has no
// GET /actions, so the window asking for it fails the test.

const ACTIONS = { ...CONFIG, actions: true }

function cardSite(sites: Sites, lang: Lang = 'en'): Chatbot {
  const bot = setUp(sites, lang === 'en' ? {} : { 'data-lang': lang })
  bot.config = ACTIONS
  return bot
}

/** The window open, and a way to have the next sentence's reply bring a card. */
async function openCards(page: Page, bot: Chatbot, lang: Lang = 'en') {
  const words = WORDS[lang]
  const next: Card[] = []
  bot.reply = (text) => {
    const card = next.shift()
    return card ? { reply: words.ask, action: card } : { reply: echo(text) }
  }
  const frame = await opened(page, words.launch)
  const chat = parts(frame, words)
  const offer = async (card: Card): Promise<Locator> => {
    next.push(card)
    const before = await frame.locator('.act').count()
    await ask(chat, `About ${card.id}`)
    await expect(frame.locator('.act')).toHaveCount(before + 1)
    return frame.locator('.act').nth(before)
  }
  return { frame, chat, words, offer }
}

function button(card: Locator, name: string): Locator {
  return card.getByRole('button', { name, exact: true })
}

// --- beside the boards

// What is compared of a card and its board: every element with its
// attributes and text, but where a link goes and the focus the window gives
// it; the computed styles of each part; and the business system's words.
const PIECES = ['', '.state', '.state svg', '.state .spin', '.what', '.reply', '.next', '.press', '.press button', '.press .yes', '.wa']
const PROPERTIES = ['display', 'background-color', 'color', 'border-top-color', 'border-top-width', 'border-radius', 'padding', 'margin', 'font-size', 'font-weight', 'line-height', 'white-space', 'min-height', 'gap']

interface Look {
  shape: unknown
  styles: (string[] | null)[]
  summary: string
  result: string | null
}

async function look(card: Locator): Promise<Look> {
  return card.evaluate(
    (root, [pieces, properties]) => {
      const kept = (element: Element) =>
        [...element.attributes]
          .map((attribute) => attribute.name)
          .filter((name) => !['tabindex', 'href', 'target', 'rel', 'referrerpolicy'].includes(name))
          .sort()
          .map((name) => `${name}=${element.getAttribute(name)}`)
      const shape = (node: Node): unknown =>
        node.nodeType === Node.TEXT_NODE
          ? node.textContent
          : [(node as Element).tagName.toLowerCase(), ...kept(node as Element), [...node.childNodes].map(shape)]
      const styles = pieces.map((piece) => {
        const found = piece ? root.querySelector(piece) : root
        if (!found) return null
        const computed = getComputedStyle(found)
        return properties.map((name) => computed.getPropertyValue(name))
      })
      return {
        shape: shape(root),
        styles,
        summary: root.querySelector('.what')?.textContent ?? '',
        result: root.querySelector('.reply')?.textContent ?? null,
      }
    },
    [PIECES, PROPERTIES] as const,
  )
}

// Each board comes in these widths and languages.
const VARIANTS = [
  { suffix: 'desktop', lang: 'en', viewport: DESKTOP },
  { suffix: 'phone', lang: 'en', viewport: PHONE },
  { suffix: 'desktop-zh', lang: 'zh', viewport: DESKTOP },
  { suffix: 'phone-zh', lang: 'zh', viewport: PHONE },
  { suffix: 'phone-ms', lang: 'ms', viewport: PHONE },
] as const

type Variant = (typeof VARIANTS)[number]

/** The board's card, opened on the website's origin with the design's own CSS. */
async function board(page: Page, sites: Sites, name: string, variant: Variant): Promise<Look> {
  const file = `action-${name}-${variant.suffix}.html`
  sites.serve(`${HOST}/boards/${file}`, { body: design(`boards/${file}`) })
  sites.serve(`${HOST}/chat.css`, { body: design('chat.css'), type: 'text/css; charset=utf-8' })
  sites.serve(`${HOST}/action.css`, { body: design('action.css'), type: 'text/css; charset=utf-8' })
  sites.serve(`${HOST}/favicon.ico`, { body: '', type: 'image/x-icon' })
  await page.goto(`${HOST}/boards/${file}`)
  return look(page.locator('.act'))
}

/** A board, the card the server gives for it, and the COPY keys of its top row and the words under it. */
interface Drawing {
  board: string
  card: Partial<Card>
  top: string
  next: string | null
}

// README "哪种状态画哪张", one line each.
const ROWS: { row: string; drawings: Drawing[] }[] = [
  {
    row: 'draft',
    drawings: [
      { board: 'check', card: { status: 'draft' }, top: 'check', next: 'valid' },
      { board: 'long', card: { status: 'draft' }, top: 'check', next: 'valid' },
    ],
  },
  // Only how it is drawn: asking again every 3 seconds is CHAT-TASK-222's.
  { row: 'sending', drawings: [{ board: 'sending', card: { status: 'sending', expires_in: null }, top: 'sending', next: null }] },
  { row: 'pending', drawings: [{ board: 'pending', card: { status: 'pending', member: true, expires_in: null }, top: 'pending', next: 'pending2' }] },
  {
    row: 'done, approved, rejected, lapsed and expired',
    drawings: (['done', 'approved', 'rejected', 'lapsed', 'expired'] as const).map((status) => ({
      board: status,
      card: { status, expires_in: null },
      top: status,
      next: status === 'lapsed' || status === 'expired' ? 'again' : null,
    })),
  },
  { row: 'failed with CONFLICT', drawings: [{ board: 'changed', card: { status: 'failed', code: 'CONFLICT' }, top: 'changed', next: 'changed2' }] },
  { row: 'failed with another code', drawings: [{ board: 'refused', card: { status: 'failed', code: 'NOT_ALLOWED' }, top: 'refused', next: 'refused2' }] },
  { row: 'cancelled with RISK_CHANGED', drawings: [{ board: 'changed', card: { status: 'cancelled', code: 'RISK_CHANGED' }, top: 'changed', next: 'changed2' }] },
  { row: 'cancelled with CLOSED', drawings: [{ board: 'shut', card: { status: 'cancelled', code: 'CLOSED' }, top: 'shut', next: 'shut2' }] },
  { row: 'cancelled with no code', drawings: [{ board: 'cancelled', card: { status: 'cancelled' }, top: 'cancelled', next: null }] },
  {
    row: 'unknown with no code',
    drawings: [
      { board: 'unsure', card: { status: 'unknown', can_recheck: true }, top: 'unsure', next: 'unsure2' },
      { board: 'late', card: { status: 'unknown', can_recheck: false }, top: 'unsure', next: 'late' },
    ],
  },
  {
    row: 'unknown with CLOSED',
    drawings: [
      { board: 'late', card: { status: 'unknown', code: 'CLOSED', can_recheck: false }, top: 'unsure', next: 'late' },
      { board: 'unsure', card: { status: 'unknown', code: 'CLOSED', can_recheck: true }, top: 'unsure', next: 'unsure2' },
    ],
  },
]

for (const { row, drawings } of ROWS) {
  for (const variant of VARIANTS) {
    test(`${row} is drawn as ${drawings.map((drawing) => `action-${drawing.board}`).join(' and ')}-${variant.suffix}`, async ({ page, sites }) => {
      await page.setViewportSize(variant.viewport)
      const bot = cardSite(sites, variant.lang)
      const wanted: Look[] = []
      for (const drawing of drawings) wanted.push(await board(page, sites, drawing.board, variant))
      const { frame, words, offer } = await openCards(page, bot, variant.lang)
      for (const [at, drawing] of drawings.entries()) {
        const card = await offer(bot.card({ ...drawing.card, summary: wanted[at].summary, result: wanted[at].result }))
        expect(await look(card)).toEqual(wanted[at])
        await expect(card.getByRole('status')).toHaveText(words[drawing.top])
        await expect(card).toHaveAttribute('aria-label', words[drawing.top])
        if (drawing.next) await expect(card.locator('.next')).toHaveText(words[drawing.next])
        else await expect(card.locator('.next')).toHaveCount(0)
      }
      // Only drawn: nothing was pressed, nothing else asked for.
      expect(bot.presses).toEqual([])
      await expect(frame.locator('.trouble')).toHaveCount(0)
    })
  }
}

test('pending for someone not signed in says it shows in this chat; failed with no words of the business system’s has only refused2', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { offer } = await openCards(page, bot)
  const pending = await offer(bot.card({ status: 'pending', member: false, result: 'Waiting for review' }))
  await expect(pending.locator('.next')).toHaveText(WORDS.en.pending3)
  await expect(pending.locator('.reply')).toHaveText('Waiting for review')
  // A second summary the same as the first is not drawn twice.
  const same = await offer(bot.card({ status: 'pending', member: true, result: SUMMARY }))
  await expect(same.locator('.reply')).toHaveCount(0)
  await expect(same.locator('.next')).toHaveText(WORDS.en.pending2)
  const refused = await offer(bot.card({ status: 'failed', code: null, result: null }))
  await expect(refused.getByRole('status')).toHaveText(WORDS.en.refused)
  await expect(refused.locator('.reply')).toHaveCount(0)
  await expect(refused.locator('.next')).toHaveText(WORDS.en.refused2)
})

// --- the three buttons

for (const lang of LANGS) {
  test(`pressed, the words are COPY.md’s in ${lang}, in the same card throughout`, async ({ page, sites }) => {
    const bot = cardSite(sites, lang)
    bot.pressed = (press, card) => {
      if (card.status === 'unknown') return { action: card, not_through: 'minute' }
      if (press === 'cancel') return 503
      return { action: { ...card, status: 'pending', expires_in: null } }
    }
    const { frame, words, offer } = await openCards(page, bot, lang)

    const card = await offer(bot.card())
    await expect(card.getByRole('button')).toHaveText([words.cancel, words.confirm])
    const release = bot.hold('press')
    const first = await card.elementHandle()
    await button(card, words.confirm).click()
    await expect(card.getByRole('status')).toHaveText(words.sending)
    await expect(card).toHaveAttribute('aria-label', words.sending)
    await expect(card.locator('.state .spin')).toBeVisible()
    release()
    await expect(card.getByRole('status')).toHaveText(words.pending)
    await expect(card.locator('.next')).toHaveText(words.pending3)
    // The same card, not another bubble.
    expect(await card.evaluate((element, earlier) => element === earlier, first)).toBe(true)
    await expect(frame.locator('.act')).toHaveCount(1)

    const unsure = await offer(bot.card({ status: 'unknown', can_recheck: true }))
    const again = bot.hold('press')
    await button(unsure, words.recheck).click()
    await expect(unsure.getByRole('status')).toHaveText(words.checking)
    await expect(unsure.getByRole('button')).toHaveCount(0)
    again()
    await expect(unsure.locator('.next')).toHaveText(words.still)
    await expect(button(unsure, words.recheck)).toBeEnabled()

    const draft = await offer(bot.card())
    await button(draft, words.cancel).click()
    await expect(frame.getByRole('alert')).toHaveText(words.notcancelled)

    const late = await offer(bot.card({ status: 'unknown', can_recheck: false }))
    await expect(late.getByRole('link', { name: words.go })).toHaveAttribute('href', CONFIG.whatsapp_url)
  })
}

test('Confirm sends {} once to its card’s address with the credential, the buttons go, and the card is drawn as the server says', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { chat, offer } = await openCards(page, bot)
  const made = bot.card()
  const card = await offer(made)
  const release = bot.hold('press')
  await button(card, WORDS.en.confirm).dblclick()
  await expect(card.getByRole('button')).toHaveCount(0)
  await expect(card).toHaveClass('act')
  await chat.input.fill('Meanwhile')
  await expect(chat.send).toBeDisabled()
  release()
  await expect(card.getByRole('status')).toHaveText(WORDS.en.pending)
  await expect(chat.send).toBeEnabled()
  expect(bot.presses).toEqual([{ id: made.id, press: 'confirm', credential: 'credential-1', body: {} }])
})

test('Cancel only greys the buttons, then the card says it is cancelled; the buttons gone, the focus is on the card', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { frame, offer } = await openCards(page, bot)
  const card = await offer(bot.card())
  const release = bot.hold('press')
  await button(card, WORDS.en.cancel).click()
  await expect(card.getByRole('button')).toHaveText([WORDS.en.cancel, WORDS.en.confirm])
  await expect(button(card, WORDS.en.cancel)).toBeDisabled()
  await expect(button(card, WORDS.en.confirm)).toBeDisabled()
  await expect(card.getByRole('status')).toHaveText(WORDS.en.check)
  release()
  await expect(card.getByRole('status')).toHaveText(WORDS.en.cancelled)
  await expect(card).toHaveClass('act gone')
  await expect(card.getByRole('button')).toHaveCount(0)
  expect(await active(frame)).toBe('div.act gone')
  expect(bot.presses.map((pressed) => pressed.press)).toEqual(['cancel'])
})

test('while one card is pressed every other card’s buttons and Send are grey; while a card waits the visitor may ask something else', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { chat, offer } = await openCards(page, bot)
  const unsure = await offer(bot.card({ status: 'unknown', can_recheck: true }))
  const draft = await offer(bot.card())

  // Waiting to be pressed, a sentence goes as ever; while it is answered the buttons are grey.
  const answering = bot.hold('reply')
  await ask(chat, 'What about shipping?')
  await expect(button(draft, WORDS.en.confirm)).toBeDisabled()
  await expect(button(unsure, WORDS.en.recheck)).toBeDisabled()
  answering()
  await expect(chat.bubbles.last()).toHaveText(echo('What about shipping?'))
  await expect(button(draft, WORDS.en.confirm)).toBeEnabled()

  const release = bot.hold('press')
  await button(draft, WORDS.en.confirm).click()
  await expect(button(unsure, WORDS.en.recheck)).toBeDisabled()
  await chat.input.fill('And returns?')
  await expect(chat.send).toBeDisabled()
  await chat.input.press('Enter')
  await button(unsure, WORDS.en.recheck).click({ force: true })
  release()
  await expect(draft.getByRole('status')).toHaveText(WORDS.en.pending)
  await expect(button(unsure, WORDS.en.recheck)).toBeEnabled()
  await expect(chat.send).toBeEnabled()
  await expect(chat.input).toHaveValue('And returns?')
  expect(bot.presses.map((pressed) => pressed.press)).toEqual(['confirm'])
  expect(bot.said.map((sentence) => sentence.text)).not.toContain('And returns?')
})

// --- not answered with a card (15.21, "220 单独在的时候"), in Chinese: no word of "没有提交" by the window

const FAILURES: [string, Failure][] = [
  ['no network', null],
  ['a 502 with no code', { status: 502 }],
  ['503 busy', { status: 503, detail: 'busy' }],
  ['503 unsure', { status: 503, detail: 'unsure' }],
  ['409 answering_another', { status: 409, detail: 'answering_another' }],
  ['429 for the minute', { status: 429, detail: 'minute' }],
  ['403 identity_expired', { status: 403, detail: 'identity_expired' }],
  ['401', 401],
  ['404 no_such_action', { status: 404, detail: 'no_such_action' }],
  ['a 200 with no card', { status: 200 }],
]

// Every line of COPY.md's that says nothing was submitted.
const NOT_SUBMITTED = ['notsent', 'changed', 'shut', 'expired', 'cancelled'] as const

async function nothingSubmittedSaid(frame: Frame): Promise<void> {
  for (const key of NOT_SUBMITTED) await expect(frame.locator('body')).not.toContainText(WORDS.zh[key])
  await expect(frame.locator('body')).not.toContainText('，没有提交')
}

for (const [title, failure] of FAILURES) {
  test(`Confirm and Check again answered with ${title} draw “not sure”, never “not submitted”`, async ({ page, sites }) => {
    const words = WORDS.zh
    const bot = cardSite(sites, 'zh')
    bot.pressed = () => failure
    const { frame, chat, offer } = await openCards(page, bot, 'zh')
    const card = await offer(bot.card())
    await button(card, words.confirm).click()
    await expect(card.getByRole('status')).toHaveText(words.unsure)
    await expect(card).toHaveClass('act warn')
    await expect(card.locator('.next')).toHaveText(words.unsure2)
    await expect(card.getByRole('button')).toHaveText([words.recheck])
    await nothingSubmittedSaid(frame)
    await expect(chat.send).toBeDisabled()
    await chat.input.fill('还在吗')
    await expect(chat.send).toBeEnabled()

    await button(card, words.recheck).click()
    await expect(card.locator('.next')).toHaveText(words.still)
    await expect(button(card, words.recheck)).toBeEnabled()
    await nothingSubmittedSaid(frame)
    expect(bot.presses.map((pressed) => pressed.press)).toEqual(['confirm', 'confirm'])
  })

  test(`Cancel answered with ${title} has its buttons back and says it was not cancelled, with no Check again`, async ({ page, sites }) => {
    const words = WORDS.zh
    const bot = cardSite(sites, 'zh')
    bot.pressed = () => failure
    const { frame, offer } = await openCards(page, bot, 'zh')
    const card = await offer(bot.card())
    await button(card, words.cancel).click()
    await expect(frame.getByRole('alert')).toHaveText(words.notcancelled)
    await expect(card).toHaveClass('act')
    await expect(card.getByRole('status')).toHaveText(words.check)
    await expect(card.locator('.next')).toHaveText(words.valid)
    await expect(card.getByRole('button')).toHaveText([words.cancel, words.confirm])
    await expect(button(card, words.cancel)).toBeEnabled()
    await expect(frame.getByRole('button', { name: words.recheck })).toHaveCount(0)
    await nothingSubmittedSaid(frame)
    expect(await frame.locator('.act + .trouble').count()).toBe(1)

    // The red words go at the next press.
    bot.pressed = (_press, made) => ({ action: { ...made, status: 'cancelled', expires_in: null } })
    await button(card, words.cancel).click()
    await expect(card.getByRole('status')).toHaveText(words.cancelled)
    await expect(frame.getByRole('alert')).toHaveCount(0)
  })
}

// --- the business system's words

test('a card’s words are only text: markup, addresses and asterisks as they are, line breaks kept, a long one in full', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { frame, offer } = await openCards(page, bot)
  const lines = Array.from({ length: 60 }, (_, at) => `Line ${at + 1}: 1 × item, RM ${at + 1}.00`)
  const summary = `<b>Order</b> <img src="x"> <a href="https://evil.example">here</a>\nhttps://www.example.com/refund *RM 59.00* &amp;\n\n${lines.join('\n')}`
  const result = '<script>alert(1)</script> *Done* https://www.example.com/track'
  const card = await offer(bot.card({ status: 'done', summary, result, expires_in: null }))
  await expect(card.locator('.what')).toHaveJSProperty('textContent', summary)
  await expect(card.locator('.reply')).toHaveJSProperty('textContent', result)
  await expect(card.locator('.what *, .reply *')).toHaveCount(0)
  await expect(card.locator('b, img, a, strong, script')).toHaveCount(0)
  // In full: nothing cut off or folded away, the last line there to scroll to.
  const what = card.locator('.what')
  expect(await what.evaluate((element) => element.scrollHeight - element.clientHeight)).toBe(0)
  expect(await what.evaluate((element) => getComputedStyle(element).whiteSpace)).toBe('pre-line')
  await what.evaluate((element) => element.scrollIntoView({ block: 'end' }))
  await expect(card.locator('.reply')).toBeInViewport()
})

for (const [title, viewport] of [
  ['a desktop', DESKTOP],
  ['a phone', PHONE],
] as const) {
  test(`on ${title} a card that fits is in sight with its buttons; a longer one from its top`, async ({ page, sites }) => {
    await page.setViewportSize(viewport)
    const bot = cardSite(sites)
    const { chat, offer } = await openCards(page, bot)
    const log = await box(chat.log)
    const short = await offer(bot.card())
    const confirm = await box(button(short, WORDS.en.confirm))
    expect(confirm.y + confirm.height).toBeLessThanOrEqual(log.y + log.height)

    const long = Array.from({ length: 80 }, (_, at) => `Line ${at + 1}`).join('\n')
    const tall = await offer(bot.card({ summary: long }))
    const top = await box(tall)
    expect(top.height).toBeGreaterThan(log.height)
    expect(top.y).toBeGreaterThanOrEqual(log.y)
    expect(top.y).toBeLessThanOrEqual(log.y + 20)
    await expect(tall.getByRole('status')).toBeInViewport()
    await expect(button(tall, WORDS.en.confirm)).not.toBeInViewport()
  })
}

// --- the focus and the keyboard

/** Shift+Tab from where the focus is until `target` has it. */
async function backTo(page: Page, target: Locator): Promise<void> {
  for (let tries = 0; tries < 8; tries++) {
    if (await target.evaluate((element) => element === document.activeElement)) return
    await page.keyboard.press('Shift+Tab')
  }
  await expect(target).toBeFocused()
}

test('a card takes no focus; pressed from the keyboard alone, the focus goes to the card as its buttons go, and stays there', async ({ page, sites }) => {
  const bot = cardSite(sites)
  // The first press not answered; the next one, Check again, answered with done.
  bot.pressed = (_press, card) => (bot.presses.length === 1 ? 502 : { action: { ...card, status: 'done', expires_in: null } })
  const { frame, chat, offer } = await openCards(page, bot)
  const card = await offer(bot.card())
  await expect(chat.input).toBeFocused()
  await expect(card).toHaveAttribute('tabindex', '-1')

  await backTo(page, button(card, WORDS.en.confirm))
  const release = bot.hold('press')
  await page.keyboard.press('Enter')
  await expect(card.getByRole('status')).toHaveText(WORDS.en.sending)
  await expect(card).toBeFocused()
  release()
  // Not answered with a card: "not sure", the focus still on the card.
  await expect(card.getByRole('status')).toHaveText(WORDS.en.unsure)
  await expect(card).toBeFocused()

  await page.keyboard.press('Tab')
  await expect(button(card, WORDS.en.recheck)).toBeFocused()
  await page.keyboard.press('Space')
  await expect(card.getByRole('status')).toHaveText(WORDS.en.done)
  await expect(card).toBeFocused()
  expect(await active(frame)).toBe('div.act ok')
  expect(bot.presses.map((pressed) => pressed.press)).toEqual(['confirm', 'confirm'])
})

test('Cancel from the keyboard: the focus goes to the card as the buttons go grey, and the focus elsewhere is not moved by a card', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { chat, offer } = await openCards(page, bot)
  const card = await offer(bot.card())
  await backTo(page, button(card, WORDS.en.cancel))
  const release = bot.hold('press')
  await page.keyboard.press('Enter')
  await expect(button(card, WORDS.en.cancel)).toBeDisabled()
  await expect(card).toBeFocused()
  release()
  await expect(card.getByRole('status')).toHaveText(WORDS.en.cancelled)
  await expect(card).toBeFocused()

  await chat.input.focus()
  const other = await offer(bot.card())
  await expect(chat.input).toBeFocused()
  await expect(other.getByRole('button')).toHaveCount(2)
})

// --- as it was, where there are no cards

test('a channel with no actions draws no card even if a reply brings one, and the window is as it was', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.reply = () => ({ reply: WORDS.en.ask, action: bot.card() })
  const frame = await opened(page)
  const chat = parts(frame)
  await ask(chat, 'Return it')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Return it', WORDS.en.ask])
  await expect(frame.locator('.act')).toHaveCount(0)
  await expect(chat.send).toBeDisabled()
  await chat.input.fill('More')
  await expect(chat.send).toBeEnabled()
})

test('a reply with no card, where the channel has actions, is drawn as ever', async ({ page, sites }) => {
  const bot = cardSite(sites)
  bot.reply = (text) => ({ reply: echo(text), action: null })
  const chat: Parts = parts(await opened(page))
  await ask(chat, 'Hello')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Hello', echo('Hello')])
  await expect(chat.log.locator('.act')).toHaveCount(0)
})

test('action.css’s variables are in the window’s chat.css, with its values', async ({ page, sites }) => {
  cardSite(sites)
  const frame = await opened(page)
  const root = /:root\s*\{([^}]*)\}/.exec(design('action.css'))![1]
  const variables = [...root.matchAll(/(--wc-[a-z-]+):\s*([^;]+);/g)].map((found) => [found[1], found[2].trim()])
  expect(variables.length).toBe(5)
  const computed = await frame.evaluate(
    (names) => names.map((name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()),
    variables.map(([name]) => name),
  )
  expect(computed).toEqual(variables.map(([, value]) => value))
})

/*
 * The web chat window inside the iframe (CHAT-TASK-171).
 *
 * docs/product/DESIGN_WEB_CHAT.md D-5, 5.1, 5.3 and section 13; what it looks
 * like is the part of docs/design/web-chat/README.md that is the iframe's, its
 * words COPY.md, its colours and sizes chat.css. Written by hand and served as
 * it is: no build, no framework, nothing inline, as the frame's CSP allows none.
 *
 * It reads its site_key and language from its own address and asks for
 * /config. Once the top of the window is drawn it tells the website it is
 * ready, without waiting for an earlier conversation; with no config it says
 * nothing, and the loader shows "not available" by itself. Close and Esc tell
 * the website to close it.
 *
 * A conversation is opened only before the first sentence. Its credential is
 * kept in localStorage under a key with the site_key in it, or only in memory
 * where the browser allows no storage. With a credential the earlier
 * conversation is read back, the log empty and Send grey meanwhile, and drawn
 * after the greeting; one that cannot be read back is, for now, as if there
 * were none, and the credential is kept (what else it shows is CHAT-TASK-172's).
 *
 * Each sentence has a UUID for its message_id. While it is answered three dots
 * show and Send is grey, and the visitor may type on. A reply marked as the
 * fixed one for a person gets a WhatsApp button under it. A sentence that did
 * not go through stays where it is and Send comes back (how it looks
 * otherwise is CHAT-TASK-172's).
 *
 * The AI's words are only ever text in the page: *bold* and https links are
 * the two things made of them, the links opening a new tab with no referrer.
 * Nothing is ever parsed as HTML.
 */
(function () {
  'use strict'

  var API = '/api/widget/v1'
  var READY = 'acuven-chat:ready'
  var CLOSE = 'acuven-chat:close'
  // The most a sentence may be, in UTF-16 units: never more than the server counts.
  var MAX_LENGTH = 1000
  // The input grows with its words up to this, in pixels, then scrolls (README).
  var TALLEST = 120
  // This close to the bottom of the log, in pixels, is at the bottom.
  var NEAR = 24
  var TOUCH = '(pointer: coarse)'
  var SVG = 'http://www.w3.org/2000/svg'
  var WHATSAPP = 'M12 2a10 10 0 0 0-8.6 15.1L2 22l5-1.3A10 10 0 1 0 12 2zm0 1.8a8.2 8.2 0 1 1-4.3 15.2l-.3-.2-2.9.8.8-2.9-.2-.3A8.2 8.2 0 0 1 12 3.800zM8.500 7.200c-.2 0-.5 0-.7.3-.3.300-1 1-1 2.300 0 1.400 1 2.700 1.100 2.900.2.200 2 3.100 4.900 4.200 2.400 1 2.900.8 3.400.7.5 0 1.700-.7 1.900-1.300.2-.7.2-1.200.2-1.300-.1-.2-.3-.2-.6-.4l-1.900-.9c-.3-.1-.5-.1-.7.1l-.8 1.100c-.2.200-.300.200-.600.100-.300-.200-1.200-.500-2.300-1.400-.8-.8-1.400-1.700-1.600-2-.1-.2 0-.4.100-.500l.500-.6.300-.5v-.5l-.9-2.100c-.200-.5-.4-.5-.6-.5z'

  // *bold*: one pair of single asterisks, round words that start and end with no space.
  var BOLD = /\*([^\s*](?:[^*\n]*[^\s*])?)\*/g
  // An https address, up to a space, a quote, an angle bracket or an asterisk.
  var LINK = /https:\/\/[^\s<>"'`*]+/g
  // What a sentence puts after an address is not part of it.
  var TRAILING = /[.,;:!?)\]}'"…。，、；：！？）】」』]+$/

  var COPY = {
    en: {
      launch: 'Chat with us',
      close: 'Close chat',
      role: 'AI assistant',
      person: 'Talk to a person on WhatsApp',
      type: 'Type your question',
      send: 'Send',
      notice: 'AI answers can be wrong. Please don’t send passwords, ID or card numbers.',
      privacy: 'Privacy policy',
      typing: 'Writing a reply',
      go: 'Continue on WhatsApp'
    },
    zh: {
      launch: '在线咨询',
      close: '关闭窗口',
      role: 'AI 助理',
      person: '到 WhatsApp 找真人',
      type: '输入您的问题',
      send: '发送',
      notice: '由 AI 回答，可能出错。请不要发送密码、证件号或银行卡号。',
      privacy: '隐私政策',
      typing: '正在回答',
      go: '到 WhatsApp 继续'
    },
    ms: {
      launch: 'Sembang dengan kami',
      close: 'Tutup sembang',
      role: 'Pembantu AI',
      person: 'Hubungi staf kami di WhatsApp',
      type: 'Taip soalan anda',
      send: 'Hantar',
      notice: 'Jawapan AI mungkin silap. Jangan hantar kata laluan, nombor IC atau nombor kad.',
      privacy: 'Dasar privasi',
      typing: 'Sedang menulis jawapan',
      go: 'Teruskan di WhatsApp'
    }
  }

  var query = new URLSearchParams(location.search)
  var siteKey = query.get('site_key') || ''
  var lang = Object.prototype.hasOwnProperty.call(COPY, query.get('lang')) ? query.get('lang') : 'en'
  var copy = COPY[lang]
  var storageKey = 'acuven-chat:' + siteKey

  // What /config said; the WhatsApp link, if the channel has a number.
  var config = null
  var whatsapp = null
  // The conversation's credential, kept in localStorage too where allowed.
  var credential = remembered()
  // An earlier conversation being read back; a sentence being answered.
  var loading = false
  var answering = false
  // Whether the log is scrolled to its bottom, as the visitor last left it.
  var pinned = true

  var log, input, send, chips, dots
  // What in the window last held the focus.
  var held = null

  document.documentElement.lang = lang
  document.title = copy.launch
  window.addEventListener('focus', focused)
  document.addEventListener('focusin', function (event) { held = event.target })
  document.addEventListener('keydown', escape)

  call('GET', '/config', { query: { lang: lang } }).then(start, function () {
    // Nothing said: the loader shows "not available" by itself.
  })

  function start(found) {
    config = found || {}
    whatsapp = https(config.whatsapp_url)
    draw()
    tell(READY)
    if (credential) recall()
    else welcome([])
  }

  // --- what is drawn

  function draw() {
    var close = element('button', { type: 'button', class: 'plain icon', 'aria-label': copy.close },
      [icon(22, ['M6 6l12 12M18 6L6 18'])])
    close.addEventListener('click', function () { tell(CLOSE) })
    var head = element('header', { class: 'head' }, [
      element('span', { class: 'mark' }, [icon(20, ['M4 5h16v11H9l-5 4z', 'M8.5 10.5h7'])]),
      element('div', { class: 'who' }, [element('h1', {}, [text(config.name)]), element('p', {}, [copy.role])]),
      close
    ])
    var parts = [head]
    if (whatsapp) {
      parts.push(element('a', away(whatsapp, 'person'),
        [whatsappIcon(18), copy.person, icon(18, ['M9 6l6 6-6 6'])]))
    }

    log = element('div', { class: 'log', role: 'log' })
    log.addEventListener('scroll', function () { pinned = atBottom() })

    input = element('textarea', { rows: '1', maxlength: String(MAX_LENGTH), placeholder: copy.type, 'aria-label': copy.type })
    input.addEventListener('input', function () {
      grow()
      update()
    })
    input.addEventListener('keydown', entered)
    send = element('button', { type: 'button', class: 'send', 'aria-label': copy.send },
      [icon(22, ['M12 19V6M6 11l6-6 6 6'])])
    send.addEventListener('click', function () {
      submit()
      if (!touch()) input.focus()
    })

    var notice = element('p', { class: 'notice' }, [copy.notice])
    var privacy = https(config.privacy_url)
    if (privacy) notice.append(' ', element('a', away(privacy), [copy.privacy]))
    var foot = element('footer', { class: 'foot' }, [notice, element('div', { class: 'ask' }, [input, send])])

    parts.push(log, foot)
    document.body.append(element('div', { class: 'wc' }, parts))
    window.addEventListener('resize', function () { if (pinned) toBottom() })
    update()
  }

  // The greeting, then the conversation so far; the quick questions while nothing is said.
  function welcome(messages) {
    log.replaceChildren(bubble('ai', text(config.greeting)))
    var questions = Array.isArray(config.quick_questions) ? config.quick_questions : []
    if (messages.length === 0 && questions.length > 0) {
      chips = element('div', { class: 'chips' })
      questions.forEach(function (question) {
        var chip = element('button', { type: 'button', class: 'chip' }, [text(question)])
        chip.addEventListener('click', function () {
          say(text(question))
          if (!touch()) input.focus()
        })
        chips.append(chip)
      })
      log.append(chips)
    }
    messages.forEach(function (message) {
      log.append(bubble(message.role === 'user' ? 'me' : 'ai', message.content))
    })
    toBottom()
    update()
  }

  function bubble(kind, words) {
    var made = element('div', { class: 'msg ' + kind })
    if (kind === 'ai') rich(words, made)
    else made.textContent = words
    return made
  }

  function showDots() {
    dots = element('div', { class: 'msg ai dots', role: 'img', 'aria-label': copy.typing },
      [element('b'), element('b'), element('b')])
    log.append(dots)
  }

  function hideDots() {
    if (dots) dots.remove()
    dots = null
  }

  // --- the earlier conversation

  function recall() {
    loading = true
    update()
    call('GET', '/messages', { credential: credential }).then(function (found) {
      loading = false
      var messages = found && Array.isArray(found.messages) ? found.messages : []
      welcome(messages.filter(function (message) {
        return message && (message.role === 'user' || message.role === 'assistant') && typeof message.content === 'string'
      }))
    }, function () {
      // Not read back: for now as if there were none, the credential kept (CHAT-TASK-172).
      loading = false
      welcome([])
    })
  }

  // --- saying something

  function entered(event) {
    if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return
    // On a touch screen Enter is a new line, and only Send sends.
    if (touch()) return
    event.preventDefault()
    submit()
  }

  function submit() {
    var words = input.value
    if (!sendable(words)) return
    input.value = ''
    grow()
    say(words)
  }

  function say(words) {
    if (!sendable(words)) return
    if (chips) chips.remove()
    chips = null
    log.append(bubble('me', words))
    answering = true
    showDots()
    toBottom()
    update()
    var messageId = uuid()
    opened().then(function (held) {
      return call('POST', '/messages', { credential: held, body: { message_id: messageId, text: words } })
    }).then(answered, unsent)
  }

  // The conversation's credential, opening one first if there is none yet.
  function opened() {
    if (credential) return Promise.resolve(credential)
    return call('POST', '/conversations', { body: { language: lang } }).then(function (found) {
      if (!found || typeof found.credential !== 'string' || !found.credential) throw new Error('no credential')
      credential = found.credential
      remember(credential)
      return credential
    })
  }

  function answered(found) {
    var stay = pinned
    hideDots()
    answering = false
    log.append(bubble('ai', text(found && found.reply)))
    if (found && found.person === true && whatsapp) {
      log.append(element('a', away(whatsapp, 'wa'), [whatsappIcon(20), copy.go]))
    }
    if (stay) toBottom()
    update()
  }

  // The sentence stays where it is (how it looks otherwise is CHAT-TASK-172's).
  function unsent() {
    hideDots()
    answering = false
    update()
  }

  function sendable(words) {
    return !loading && !answering && words.trim() !== ''
  }

  function update() {
    send.disabled = !sendable(input.value)
  }

  // As tall as its words, up to TALLEST; past that it scrolls.
  function grow() {
    input.style.height = ''
    var edges = input.offsetHeight - input.clientHeight
    var wanted = input.scrollHeight + edges
    input.style.height = Math.max(Math.min(wanted, TALLEST), input.offsetHeight) + 'px'
    input.style.overflowY = wanted > TALLEST ? 'auto' : 'hidden'
  }

  // --- scrolling, focus and the website

  function atBottom() {
    return log.scrollHeight - log.scrollTop - log.clientHeight <= NEAR
  }

  function toBottom() {
    log.scrollTop = log.scrollHeight
    pinned = true
  }

  // The window given the focus with nothing in it holding it: the input, but on
  // a touch screen the window itself, so no keyboard pops up. Coming back to
  // something that held it, that gets it back: the browser may have let go of
  // it when the focus left the window.
  function focused(event) {
    if (event.target !== window || !input) return
    var active = document.activeElement
    if (active && active !== document.body && active !== document.documentElement) return
    if (held && held.isConnected && !held.disabled) held.focus()
    else if (!touch()) input.focus()
  }

  function escape(event) {
    if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented) return
    event.preventDefault()
    tell(CLOSE)
  }

  function tell(type) {
    if (window.parent !== window) window.parent.postMessage({ type: type }, '*')
  }

  function touch() {
    return !!window.matchMedia && window.matchMedia(TOUCH).matches
  }

  // --- the AI's words, as text

  function rich(words, into) {
    var at = 0
    var found
    BOLD.lastIndex = 0
    while ((found = BOLD.exec(words))) {
      linked(words.slice(at, found.index), into)
      var strong = element('strong')
      linked(found[1], strong)
      into.append(strong)
      at = BOLD.lastIndex
    }
    linked(words.slice(at), into)
  }

  function linked(words, into) {
    var pattern = new RegExp(LINK.source, 'g')
    var at = 0
    var found
    while ((found = pattern.exec(words))) {
      var address = found[0].replace(TRAILING, '')
      if (!https(address)) continue
      plain(words.slice(at, found.index), into)
      into.append(element('a', away(address), [address]))
      at = found.index + address.length
      pattern.lastIndex = at
    }
    plain(words.slice(at), into)
  }

  function plain(words, into) {
    if (words) into.append(words)
  }

  // An https address with a host, as it was given; else null.
  function https(value) {
    if (typeof value !== 'string') return null
    try {
      var parsed = new URL(value)
      return parsed.protocol === 'https:' && parsed.hostname ? value : null
    } catch (error) {
      return null
    }
  }

  // A link that opens a new tab and tells it nothing of where it came from.
  function away(address, className) {
    var attributes = { href: address, target: '_blank', rel: 'noopener noreferrer', referrerpolicy: 'no-referrer' }
    if (className) attributes.class = className
    return attributes
  }

  // --- the server

  function call(method, path, options) {
    var address = API + path + '?site_key=' + encodeURIComponent(siteKey)
    var extra = options.query || {}
    for (var name in extra) address += '&' + name + '=' + encodeURIComponent(extra[name])
    var headers = {}
    if (options.body) headers['Content-Type'] = 'application/json'
    if (options.credential) headers.Authorization = 'Bearer ' + options.credential
    return fetch(address, {
      method: method,
      headers: headers,
      body: options.body ? JSON.stringify(options.body) : undefined,
      cache: 'no-store',
      credentials: 'omit',
      referrerPolicy: 'no-referrer'
    }).then(function (response) {
      if (!response.ok) {
        var error = new Error('the server answered ' + response.status)
        error.status = response.status
        throw error
      }
      return response.status === 204 ? null : response.json()
    })
  }

  function remembered() {
    try {
      return window.localStorage.getItem(storageKey) || null
    } catch (error) {
      return null
    }
  }

  function remember(value) {
    try {
      window.localStorage.setItem(storageKey, value)
    } catch (error) {
      // Not allowed: kept in memory only, and a reload is a new conversation.
    }
  }

  function uuid() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID()
    var bytes = window.crypto.getRandomValues(new Uint8Array(16))
    bytes[6] = (bytes[6] & 0x0f) | 0x40
    bytes[8] = (bytes[8] & 0x3f) | 0x80
    var hex = Array.prototype.map.call(bytes, function (byte) { return (byte + 0x100).toString(16).slice(1) }).join('')
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
  }

  // --- making elements, never from markup

  function text(value) {
    return typeof value === 'string' ? value : ''
  }

  function element(tag, attributes, children) {
    var made = document.createElement(tag)
    for (var name in attributes) made.setAttribute(name, attributes[name])
    for (var i = 0; children && i < children.length; i++) made.append(children[i])
    return made
  }

  function icon(size, paths) {
    var svg = svgElement(size, {
      fill: 'none', stroke: 'currentColor', 'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round'
    })
    for (var i = 0; i < paths.length; i++) svg.append(path(paths[i]))
    return svg
  }

  function whatsappIcon(size) {
    var svg = svgElement(size, { fill: 'currentColor' })
    svg.append(path(WHATSAPP))
    return svg
  }

  function svgElement(size, attributes) {
    var svg = document.createElementNS(SVG, 'svg')
    var all = { 'aria-hidden': 'true', width: String(size), height: String(size), viewBox: '0 0 24 24' }
    for (var name in attributes) all[name] = attributes[name]
    for (var key in all) svg.setAttribute(key, all[key])
    return svg
  }

  function path(d) {
    var made = document.createElementNS(SVG, 'path')
    made.setAttribute('d', d)
    return made
  }
})()

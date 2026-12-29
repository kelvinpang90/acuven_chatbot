/*
 * The web chat window inside the iframe (CHAT-TASK-171, 172).
 *
 * docs/product/DESIGN_WEB_CHAT.md D-5, 5.1 with its table of errors, 5.3 and
 * section 13; what it looks like is the part of docs/design/web-chat/README.md
 * that is the iframe's, its words COPY.md, its colours and sizes chat.css.
 * Written by hand and served as it is: no build, no framework, nothing inline,
 * as the frame's CSP allows none.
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
 * after the greeting. Not read back (503, no network) it is "lost": the
 * credential kept, no greeting, Send grey, and Try again; ended (401) the
 * credential goes and it starts afresh; turned off (404) it is "stopped".
 *
 * Each sentence has a UUID for its message_id. While it is answered three dots
 * show and Send is grey, and the visitor may type on. A reply marked as the
 * fixed one for a person gets a WhatsApp button under it. A sentence that did
 * not go through stays where it is, the window's own words under it read out
 * as an alert: 401 opens a new conversation and says it once more, the same
 * message_id; 409 for it asks again every 2 seconds for up to a minute; 429
 * is "slow" for a minute's and "limit" for a day's; 404 is "stopped"; the rest
 * "failed". Only the last such sentence may be tried again, with its own
 * message_id: the server knows no other (A-2).
 *
 * End chat, there once something was said, asks first. Ended, the credential
 * goes and the window is back at its welcome at once; the server is told,
 * and whatever comes back of the conversation after is let be.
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
  // A sentence still being answered is asked about again this often, in
  // milliseconds, for at most this long from the first time it was (5.1).
  var AGAIN = 2000
  var LONGEST = 60000
  var STILL_ANSWERING = 'still_answering'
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
      go: 'Continue on WhatsApp',
      end: 'End chat',
      off: 'Chat isn’t available right now',
      off2: 'Please try again later.',
      failed: 'That didn’t go through.',
      retry: 'Try again',
      lost: 'We couldn’t load your earlier messages.',
      slow: 'You’re sending messages too quickly. Wait a minute, then try again.',
      unsent: 'Not sent',
      limit: 'We’ve reached today’s chat limit. You can still reach us on WhatsApp.',
      fresh: 'Your last chat has ended, so this is a new one.',
      sure: 'End this chat?',
      sure2: 'You won’t be able to see it here again. We keep a record of the conversation.',
      keep: 'Keep chatting'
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
      go: '到 WhatsApp 继续',
      end: '结束对话',
      off: '在线咨询暂时用不了',
      off2: '请稍后再试。',
      failed: '没有发出去。',
      retry: '重试',
      lost: '之前的对话没有加载出来。',
      slow: '发得太快了，请过一分钟再试。',
      unsent: '未发送',
      limit: '今天的在线咨询已到上限，您仍可以到 WhatsApp 找我们。',
      fresh: '上一段对话已结束，这是新的对话。',
      sure: '结束这段对话？',
      sure2: '结束后，这里就看不到了。我们会保留对话记录。',
      keep: '继续聊'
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
      go: 'Teruskan di WhatsApp',
      end: 'Tamat',
      off: 'Sembang tidak tersedia buat masa ini',
      off2: 'Sila cuba lagi nanti.',
      failed: 'Mesej tidak dapat dihantar.',
      retry: 'Cuba lagi',
      lost: 'Mesej terdahulu tidak dapat dimuatkan.',
      slow: 'Mesej dihantar terlalu cepat. Tunggu seminit, kemudian cuba lagi.',
      unsent: 'Tidak dihantar',
      limit: 'Had sembang hari ini sudah dicapai. Anda masih boleh hubungi kami di WhatsApp.',
      fresh: 'Sembang sebelum ini sudah tamat. Ini sembang baharu.',
      sure: 'Tamatkan sembang ini?',
      sure2: 'Anda tidak akan dapat melihatnya di sini lagi. Kami menyimpan rekod perbualan ini.',
      keep: 'Teruskan sembang'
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
  // An earlier conversation being read back; one that was not; a sentence being answered.
  var loading = false
  var lost = false
  var answering = false
  // The channel turned off: nothing more to say.
  var stopped = false
  // Whether something was said in this conversation: End chat is there then.
  var said = false
  // Counted up as the chat is ended: what comes back for one before is let be.
  var round = 0
  // The last sentence that did not go through and may be tried again.
  var retryable = null
  // The timer that asks again about a sentence still being answered.
  var waiting = null
  // Whether the log is scrolled to its bottom, as the visitor last left it.
  var pinned = true

  var frame, log, foot, input, send, end, chips, dots
  // The confirmation before End chat, while it is open.
  var veil = null
  // What in the window last held the focus.
  var held = null

  document.documentElement.lang = lang
  document.title = copy.launch
  window.addEventListener('focus', focused)
  document.addEventListener('focusin', function (event) { held = event.target })
  document.addEventListener('keydown', keyed)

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
    end = element('button', { type: 'button', class: 'plain' }, [copy.end])
    end.hidden = true
    end.addEventListener('click', confirmEnd)
    var head = element('header', { class: 'head' }, [
      element('span', { class: 'mark' }, [icon(20, ['M4 5h16v11H9l-5 4z', 'M8.5 10.5h7'])]),
      element('div', { class: 'who' }, [element('h1', {}, [text(config.name)]), element('p', {}, [copy.role])]),
      end,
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
    foot = element('footer', { class: 'foot' }, [notice, element('div', { class: 'ask' }, [input, send])])

    parts.push(log, foot)
    frame = element('div', { class: 'wc' }, parts)
    document.body.append(frame)
    window.addEventListener('resize', function () { if (pinned) toBottom() })
    update()
  }

  // The greeting, then the conversation so far; the quick questions while
  // nothing is said. Afresh, the note that the last one ended comes first.
  function welcome(messages, fresh) {
    log.replaceChildren()
    if (fresh) log.append(note(copy.fresh))
    log.append(bubble('ai', text(config.greeting)))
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

  // The window's own words, not the AI's: never drawn as a bubble.
  function note(words) {
    return element('div', { class: 'note' }, [words])
  }

  function trouble(children, alert) {
    return element('div', alert ? { class: 'trouble', role: 'alert' } : { class: 'trouble' }, children)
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
    var at = round
    loading = true
    lost = false
    log.replaceChildren()
    update()
    call('GET', '/messages', { credential: credential }).then(function (found) {
      if (at !== round) return
      loading = false
      var messages = found && Array.isArray(found.messages) ? found.messages : []
      messages = messages.filter(function (message) {
        return message && (message.role === 'user' || message.role === 'assistant') && typeof message.content === 'string'
      })
      said = messages.length > 0
      welcome(messages)
    }, function (error) {
      if (at !== round) return
      loading = false
      if (error.status === 404) return stop()
      if (error.status === 401) {
        // It has ended: a new one, said so.
        forget()
        said = false
        return welcome([], true)
      }
      // Not read back: the credential kept, and only Try again until it is.
      lost = true
      said = true
      var retry = element('button', { type: 'button', class: 'chip' }, [copy.retry])
      retry.addEventListener('click', function () {
        recall()
        if (!touch()) input.focus()
      })
      log.replaceChildren(element('div', { class: 'full', role: 'alert' }, [element('p', {}, [copy.lost]), retry]))
      update()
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
    // The one before may not be tried again now: the server knows only the last (A-2).
    if (retryable) settle(retryable)
    var sentence = { id: uuid(), words: words, bubble: bubble('me', words), under: [] }
    log.append(sentence.bubble)
    said = true
    attempt(sentence)
  }

  function attempt(sentence) {
    answering = true
    showDots()
    toBottom()
    update()
    post(sentence, false, round, null)
  }

  // Say `sentence`: once more with a new conversation if this one has ended,
  // unless it is that once already; again every 2 seconds while it is still
  // being answered, `since` the first time it was.
  function post(sentence, renewed, at, since) {
    opened(at).then(function (held) {
      return call('POST', '/messages', { credential: held, body: { message_id: sentence.id, text: sentence.words } })
    }).then(function (found) {
      if (at === round) answered(found)
    }, function (error) {
      if (at !== round) return
      var status = error.status
      if (status === 401 && !renewed) {
        forget()
        renew(sentence)
        return post(sentence, true, at, null)
      }
      if (status === 409 && error.detail === STILL_ANSWERING) {
        var first = since === null ? Date.now() : since
        if (Date.now() - first < LONGEST) {
          waiting = setTimeout(function () {
            waiting = null
            if (at === round) post(sentence, renewed, at, first)
          }, AGAIN)
          return
        }
      }
      if (status === 404) return stop()
      if (status === 429 && error.detail === 'day') return unsent(sentence, 'limit')
      if (status === 429 && error.detail === 'minute') return unsent(sentence, 'slow')
      unsent(sentence, 'failed')
    })
  }

  // The conversation's credential, opening one first if there is none yet.
  function opened(at) {
    if (credential) return Promise.resolve(credential)
    return call('POST', '/conversations', { body: { language: lang } }).then(function (found) {
      if (!found || typeof found.credential !== 'string' || !found.credential) throw new Error('no credential')
      // Ended meanwhile: not kept.
      if (at !== round) throw new Error('ended')
      credential = found.credential
      remember(credential)
      return credential
    })
  }

  // The last one ended: the note, the greeting and the sentence, said again.
  function renew(sentence) {
    hideDots()
    chips = null
    log.replaceChildren(note(copy.fresh), bubble('ai', text(config.greeting)), sentence.bubble)
    showDots()
    toBottom()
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

  // The sentence stays where it is, what happened under it: "failed" and
  // "slow" with Try again, "limit" with the WhatsApp button.
  function unsent(sentence, kind) {
    var stay = pinned
    hideDots()
    answering = false
    if (kind === 'limit') {
      var full = element('div', { class: 'full', role: 'alert' }, [element('p', {}, [copy.limit])])
      if (whatsapp) full.append(element('a', away(whatsapp, 'wa'), [whatsappIcon(20), copy.go]))
      sentence.under = [trouble([copy.unsent]), full]
    } else {
      var retry = element('button', { type: 'button' }, [copy.retry])
      retry.addEventListener('click', function () { again(sentence) })
      sentence.under = kind === 'slow'
        ? [trouble([copy.slow], true), trouble([retry])]
        : [trouble([copy.failed, retry], true)]
      retryable = sentence
    }
    sentence.bubble.after.apply(sentence.bubble, sentence.under)
    if (stay) toBottom()
    update()
  }

  // Try again: the same words with the same message_id.
  function again(sentence) {
    if (answering || retryable !== sentence) return
    retryable = null
    clear(sentence)
    attempt(sentence)
    if (!touch()) input.focus()
  }

  // Only "Not sent" stays under it.
  function settle(sentence) {
    retryable = null
    clear(sentence)
    sentence.under = [trouble([copy.unsent])]
    if (sentence.bubble.isConnected) sentence.bubble.after(sentence.under[0])
  }

  function clear(sentence) {
    sentence.under.forEach(function (made) { made.remove() })
    sentence.under = []
  }

  // The channel turned off: the log and the input give way to "not available";
  // the row on top stays, a way on for the visitor.
  function stop() {
    stopped = true
    loading = false
    answering = false
    hideDots()
    if (waiting) clearTimeout(waiting)
    waiting = null
    closeSure(false)
    log.replaceWith(element('div', { class: 'middle', role: 'alert' }, [
      element('h2', {}, [copy.off]),
      element('p', {}, [copy.off2])
    ]))
    foot.remove()
    update()
  }

  function sendable(words) {
    return !loading && !lost && !answering && !stopped && words.trim() !== ''
  }

  function update() {
    send.disabled = !sendable(input.value)
    end.hidden = !said || stopped
  }

  // --- ending the conversation

  // Asked first; the focus stays in the question until it is answered.
  function confirmEnd() {
    if (veil || stopped) return
    var yes = element('button', { type: 'button', class: 'yes' }, [copy.end])
    var no = element('button', { type: 'button', class: 'no' }, [copy.keep])
    yes.addEventListener('click', finish)
    no.addEventListener('click', function () { closeSure(true) })
    veil = element('div', { class: 'veil' }, [
      element('div', { class: 'sure', role: 'alertdialog', 'aria-modal': 'true', 'aria-label': copy.sure }, [
        element('h2', {}, [copy.sure]),
        element('p', {}, [copy.sure2]),
        yes,
        no
      ])
    ])
    // A press on anything but its buttons leaves the focus where it is.
    veil.addEventListener('mousedown', function (event) {
      if (!event.target.closest('button')) event.preventDefault()
    })
    for (var i = 0; i < frame.children.length; i++) frame.children[i].inert = true
    frame.append(veil)
    no.focus()
  }

  function closeSure(back) {
    if (!veil) return
    veil.remove()
    veil = null
    for (var i = 0; i < frame.children.length; i++) frame.children[i].inert = false
    if (back && !end.hidden) end.focus()
  }

  // Ended at once, not waiting for the server, which may well fail: its
  // context runs out by itself then. What comes back after is let be.
  function finish() {
    var was = credential
    round++
    if (waiting) clearTimeout(waiting)
    waiting = null
    forget()
    closeSure(false)
    hideDots()
    answering = false
    loading = false
    lost = false
    said = false
    retryable = null
    welcome([])
    if (!touch()) input.focus()
    if (was) call('POST', '/conversations/end', { credential: was, body: {} }).catch(function () {})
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
  // it when the focus left the window. With End chat being asked, that is in the question.
  function focused(event) {
    if (event.target !== window || !input) return
    var active = document.activeElement
    if (active && active !== document.body && active !== document.documentElement) return
    if (veil) {
      var back = held && veil.contains(held) ? held : veil.querySelector('.no')
      back.focus()
    } else if (held && held.isConnected && !held.disabled && !held.closest('[inert]')) held.focus()
    else if (!touch()) input.focus()
  }

  function keyed(event) {
    if (event.key === 'Tab' && veil) return cycle(event)
    if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented) return
    event.preventDefault()
    // The question first, then the window.
    if (veil) closeSure(true)
    else tell(CLOSE)
  }

  // Tab goes round the question's buttons, and nowhere else.
  function cycle(event) {
    var buttons = veil.querySelectorAll('button')
    var first = buttons[0]
    var last = buttons[buttons.length - 1]
    var active = document.activeElement
    if (veil.contains(active) && active !== (event.shiftKey ? first : last)) return
    event.preventDefault()
    var next = event.shiftKey ? last : first
    next.focus()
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
      if (response.ok) return response.status === 204 ? null : response.json()
      // The code in its detail, if it has one (section 13).
      return response.json().then(function (found) {
        return found && typeof found.detail === 'string' ? found.detail : null
      }, function () {
        return null
      }).then(function (detail) {
        var error = new Error('the server answered ' + response.status)
        error.status = response.status
        error.detail = detail
        throw error
      })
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

  function forget() {
    credential = null
    try {
      window.localStorage.removeItem(storageKey)
    } catch (error) {
      // Not allowed: there was nothing kept.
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

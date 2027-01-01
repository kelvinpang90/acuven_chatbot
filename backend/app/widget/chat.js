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
 *
 * Where /config says the channel knows members (CHAT-TASK-219,
 * DESIGN_INTEGRATION.md section 5 and 15.20), the conversation and the input
 * are hidden whenever the window is opened, from the moment it tells the
 * website to close, and are shown only once the server has checked who is
 * here with a token the website gave through the loader. Someone else, no
 * one, or a logout: the conversation and what was typed go, with no word of
 * why. Signed in since an anonymous conversation: a member's is opened
 * before the next sentence, and said to be new. Not known who is here:
 * member-noid, with Try again. Another tab's credential, changed, is taken
 * and checked too. Elsewhere the window is as it was.
 *
 * Where /config says the channel has actions (CHAT-TASK-220,
 * DESIGN_INTEGRATION.md sections 7, 9 and 15.21, the README's "确认卡与会员身份"),
 * a reply may bring a confirmation card, drawn under it without taking the
 * focus. One card is used from start to end: pressed, only its top row, the
 * words under it and its buttons change, as the status the server gives back
 * says. The business system's words on it are only ever text, line breaks
 * kept, all of them. While a card's press is being answered, or a sentence is,
 * every card's buttons and Send are grey.
 *
 * A press not answered as it should be (CHAT-TASK-221, the README's "按了没有
 * 正常答复"): only where the server says it did not go through is it said so.
 * Not known, Confirm and Cancel ask GET /actions what became of the card, and
 * Check again is still not sure; a Confirm nothing can be asked about is
 * "no connection", asked about again with the cards waiting for a result, and
 * at once with its Try again. A member's identity is renewed before Confirm
 * and Check again, and once after the server says it lapsed, the same press
 * sent again. A reply held up by a card before it moves that card to the
 * bottom, as GET /actions has it.
 *
 * The window keeps its cards up to date by itself (CHAT-TASK-222, 15.21 and
 * section 8). Opened with a conversation, it asks GET /actions at once, and
 * draws at the end the cards not on the page that have not been seen; the
 * team's results among them say "news" first. After that it asks again while
 * a card waits for a result: every 3 seconds while one is being sent, every
 * 15 while one waits for the team or is not sure, for at most half an hour
 * from the window last opened, a sentence or a press; never while the window
 * is closed or its tab hidden, and at once when it is back. One GET /actions
 * at a time, and nothing said of one that fails. A card with a result, drawn
 * in an open window, is told seen, one at a time; a sentence or a press waits
 * for the one on its way. A card's ten minutes are the server's seconds: at
 * their end its buttons go grey and GET /actions says what it is now.
 */
(function () {
  'use strict'

  var API = '/api/widget/v1'
  var READY = 'acuven-chat:ready'
  var CLOSE = 'acuven-chat:close'
  var OPENED = 'acuven-chat:opened'
  var TOKEN_REQUEST = 'acuven-chat:token-request'
  var TOKEN = 'acuven-chat:token'
  var LOGOUT = 'acuven-chat:logout'
  // How long the website has to answer for a token: the loader's five seconds and more (15.20).
  var TOKEN_WAIT = 7000
  // A member's identity that ends within this is renewed before a sentence (5.1).
  var RENEW_BEFORE = 60000
  // Checking who is here takes this long before the spinner shows (README).
  var SPIN_AFTER = 300
  // Kept beside the credential where it is a member's.
  var MEMBER = ':member'
  // Thrown where what follows is done already.
  var STALE = { stale: true }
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
  // GET /actions is asked this often while a card is being sent, this often
  // while one waits for its result, and for at most this long from the window
  // last opened, a sentence or a press, in milliseconds (15.21).
  var SENDING_AGAIN = 3000
  var LIST_AGAIN = 15000
  var LIST_LONGEST = 30 * 60000
  // /seen not answered is told again this long after, this many times in all.
  var SEEN_AGAIN = 3000
  var SEEN_TRIES = 5
  // A card's statuses that have no result yet; those told seen once drawn;
  // the team's, said to be news at an opening.
  var UNFINISHED = ['sending', 'unknown', 'pending']
  var SEEN = ['approved', 'rejected', 'lapsed', 'expired', 'done', 'failed']
  var NEWS = ['approved', 'rejected', 'lapsed']
  // What a card is compared by, to tell whether it is to be drawn again.
  var FIELDS = ['status', 'code', 'summary', 'result', 'can_recheck', 'member']
  var TOUCH = '(pointer: coarse)'
  var SVG = 'http://www.w3.org/2000/svg'
  // The icons of a card's top row, as the boards draw them.
  var ROUND = 'M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18'
  var CLIPBOARD = ['M9 4h6v3H9z', 'M9 5H6v15h12V5h-3', 'M9 12h6M9 16h4']
  var CLOCK = [ROUND, 'M12 7v5l3 2']
  var TICK = [ROUND, 'M8 12.5l2.700 2.700L16 9.500']
  var CROSS = [ROUND, 'M9 9l6 6M15 9l-6 6']
  var DASH = [ROUND, 'M8 12h8']
  var WARNING = ['M12 4L2.500 20h19z', 'M12 10v4M12 17v.01']
  // Each board of a card: its class, its icon, its top row and the words under
  // it (README "哪种状态画哪张"). Pending's words are for a member or not.
  var BOARDS = {
    check: ['', CLIPBOARD, 'check', 'valid'],
    pending: ['', CLOCK, 'pending', null],
    done: ['ok', TICK, 'done', null],
    approved: ['ok', TICK, 'approved', null],
    rejected: ['bad', CROSS, 'rejected', null],
    refused: ['bad', CROSS, 'refused', 'refused2'],
    changed: ['warn', WARNING, 'changed', 'changed2'],
    shut: ['gone', DASH, 'shut', 'shut2'],
    cancelled: ['gone', DASH, 'cancelled', null],
    expired: ['gone', CLOCK, 'expired', 'again'],
    lapsed: ['gone', CLOCK, 'lapsed', 'again'],
    unsure: ['warn', WARNING, 'unsure', 'unsure2'],
    late: ['warn', WARNING, 'unsure', 'late'],
    offline: ['warn', WARNING, 'offline', 'offline2']
  }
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
      keep: 'Keep chatting',
      verify: 'Checking it’s you…',
      noid: 'We can’t confirm it’s you right now',
      noid2: 'Your chat is still here. Try again, or refresh the page.',
      signed: 'You’re signed in, so this is a new chat.',
      check: 'Please check',
      valid: 'Valid for 10 minutes.',
      confirm: 'Confirm',
      cancel: 'Cancel',
      sending: 'Submitting…',
      pending: 'Submitted, waiting for our team',
      pending2: 'The result will show here. If you close the chat, sign in and open it again later to see it.',
      pending3: 'The result will show here, in this chat.',
      done: 'Done',
      refused: 'This couldn’t be done',
      refused2: 'Nothing was changed. To try again, just ask again.',
      changed: 'Details changed, nothing was submitted',
      changed2: 'Please ask again and we’ll check the latest details.',
      shut: 'Not available now, nothing was submitted',
      shut2: 'Please try again later, or talk to a person on WhatsApp.',
      expired: 'Expired, nothing was submitted',
      again: 'If you still want this, just ask again.',
      cancelled: 'Cancelled, nothing was submitted',
      unsure: 'We’re not sure this was submitted',
      unsure2: 'Please don’t ask for it again yet. Check again first.',
      recheck: 'Check again',
      checking: 'Checking…',
      still: 'Still not sure. Wait a few minutes, then check again.',
      late: 'Please ask our team on WhatsApp whether it went through.',
      approved: 'Approved',
      rejected: 'Not approved',
      lapsed: 'The request expired before it was approved',
      notcancelled: 'Not cancelled yet. Please press Cancel again. Nothing is submitted unless you press Confirm.',
      notsent: 'Not submitted. Please press Confirm again.',
      slowcard: 'Too many tries. Wait a minute, then press Confirm again.',
      offline: 'No connection, we can’t tell if this was submitted',
      offline2: 'Check your connection, then try again. It won’t be submitted twice.',
      news: 'There’s an update on your request.'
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
      keep: '继续聊',
      verify: '正在核对您的身份…',
      noid: '暂时确认不了您的身份',
      noid2: '对话还在。请重试，或刷新网页。',
      signed: '您已登录，这是新的对话。',
      check: '请核对',
      valid: '10 分钟内有效。',
      confirm: '确认',
      cancel: '取消',
      sending: '正在提交…',
      pending: '已提交，等工作人员确认',
      pending2: '有结果会显示在这里。关掉窗口也没关系，之后登录网站再打开就看得到。',
      pending3: '有结果会显示在这段对话里。',
      done: '已办好',
      refused: '没有办成',
      refused2: '什么都没有改动。想再办，请再说一次。',
      changed: '内容有变，没有提交',
      changed2: '请再说一次，我们会照最新的内容重新核对。',
      shut: '现在办不了，没有提交',
      shut2: '请稍后再试，或到 WhatsApp 找真人。',
      expired: '已过期，没有提交',
      again: '还想办的话，请再说一次。',
      cancelled: '已取消，没有提交',
      unsure: '不确定有没有提交成功',
      unsure2: '请先不要重新申请，按「再查一次」。',
      recheck: '再查一次',
      checking: '正在查…',
      still: '还是不确定。请过几分钟再查一次。',
      late: '请到 WhatsApp 问我们的同事，有没有提交成功。',
      approved: '已批准',
      rejected: '没有批准',
      lapsed: '申请过期了，没有办理',
      notcancelled: '还没有取消，请再按一次「取消」。不按「确认」就不会提交。',
      notsent: '没有提交上去，请再按一次「确认」。',
      slowcard: '太频繁了，请过一分钟再按「确认」。',
      offline: '网络断了，还不知道有没有提交',
      offline2: '请检查网络后重试，不会重复提交。',
      news: '您之前的申请有结果了。'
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
      keep: 'Teruskan sembang',
      verify: 'Mengesahkan identiti anda…',
      noid: 'Kami tidak dapat mengesahkan identiti anda sekarang',
      noid2: 'Sembang anda masih ada. Cuba lagi, atau muat semula halaman.',
      signed: 'Anda telah log masuk, jadi ini sembang baharu.',
      check: 'Sila semak',
      valid: 'Sah selama 10 minit.',
      confirm: 'Sahkan',
      cancel: 'Batal',
      sending: 'Sedang dihantar…',
      pending: 'Dihantar, menunggu staf kami',
      pending2: 'Keputusan akan dipaparkan di sini. Jika anda tutup sembang, log masuk dan buka semula nanti untuk melihatnya.',
      pending3: 'Keputusan akan dipaparkan di sini, dalam sembang ini.',
      done: 'Selesai',
      refused: 'Tidak dapat dilakukan',
      refused2: 'Tiada apa-apa diubah. Untuk cuba lagi, minta sekali lagi.',
      changed: 'Butiran berubah, tiada apa-apa dihantar',
      changed2: 'Sila minta sekali lagi dan kami akan semak butiran terkini.',
      shut: 'Tidak tersedia sekarang, tiada apa-apa dihantar',
      shut2: 'Sila cuba lagi nanti, atau hubungi staf kami di WhatsApp.',
      expired: 'Tamat tempoh, tiada apa-apa dihantar',
      again: 'Jika masih mahu, minta sekali lagi.',
      cancelled: 'Dibatalkan, tiada apa-apa dihantar',
      unsure: 'Kami tidak pasti ini telah dihantar',
      unsure2: 'Jangan minta semula dahulu. Semak semula dulu.',
      recheck: 'Semak semula',
      checking: 'Sedang menyemak…',
      still: 'Masih tidak pasti. Tunggu beberapa minit, kemudian semak semula.',
      late: 'Sila tanya staf kami di WhatsApp sama ada ia berjaya dihantar.',
      approved: 'Diluluskan',
      rejected: 'Tidak diluluskan',
      lapsed: 'Permohonan tamat tempoh sebelum diluluskan',
      notcancelled: 'Belum dibatalkan. Sila tekan Batal sekali lagi. Tiada apa-apa dihantar selagi anda tidak tekan Sahkan.',
      notsent: 'Tidak dihantar. Sila tekan Sahkan sekali lagi.',
      slowcard: 'Terlalu kerap. Tunggu seminit, kemudian tekan Sahkan semula.',
      offline: 'Tiada sambungan, belum pasti sama ada dihantar',
      offline2: 'Semak sambungan anda, kemudian cuba lagi. Ia tidak akan dihantar dua kali.',
      news: 'Ada kemas kini tentang permohonan anda.'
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

  // Members (15.20): whether the channel knows them; whether the credential is
  // a member's, and when its identity ends, in milliseconds.
  var identity = false
  var member = false
  var expiresAt = null
  var expiry = null
  // The conversation and the input hidden, and what is drawn in their place.
  var masked = false
  var shade = null
  var spinning = null
  // Closed by the window and not shown again yet.
  var shut = false
  // Counted up as a check of who is here starts, or is given up: what comes back for one before is let be.
  var checks = 0
  // Whether the conversation in hand has been read back.
  var recalled = true
  // Until the window is opened again: a token refused, and a website that never answers.
  var refused = false
  var silent = false
  // The token asked for and not yet given.
  var asking = null

  // Cards (15.21): whether the channel has actions; the cards drawn; the one
  // whose press is being answered.
  var actions = false
  var cards = []
  var pressing = null
  // GET /actions (CHAT-TASK-221, 222): the one on its way, with the round it
  // is for; a reply held up whose cards are still to be moved; and the window
  // closed by itself since.
  var listing = null
  var moving = false
  var closedAway = false
  // Asking again (222): the timer and when it is due; when the half hour
  // started; stopped by a 401 or 404; another wanted once the one on its way
  // answers; the next to be an opening's; and whether the conversation read
  // back had nothing in it, nothing said since.
  var pollTimer = null
  var pollDue = 0
  var pollSince = 0
  var pollHalted = false
  var pollWanted = false
  var openingAsk = false
  var emptyRecall = false
  // The cards taken away, never drawn again.
  var dropped = []
  // /seen (222): the one on its way; the timer to tell it again; a renewal of
  // the identity it waits for.
  var seeing = null
  var seenTimer = null
  var seenPaused = false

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
  window.addEventListener('message', heard)
  window.addEventListener('storage', storageChanged)

  call('GET', '/config', { query: { lang: lang } }).then(start, function () {
    // Nothing said: the loader shows "not available" by itself.
  })

  function start(found) {
    config = found || {}
    whatsapp = https(config.whatsapp_url)
    identity = config.identity === true
    actions = config.actions === true
    // Only the cards care whether the tab is shown.
    if (actions) document.addEventListener('visibilitychange', tabTurned)
    draw()
    if (identity) mask('verify')
    tell(READY)
    if (identity) {
      // Opened the first time: no "opened" comes for it.
      member = !!credential && storedMember()
      recalled = !credential
      if (!credential) welcome([])
      return check()
    }
    // A member's, from before the channel stopped knowing members: not read back (15.20).
    if (credential && storedMember()) return drop(true)
    if (credential) recall()
    else welcome([])
  }

  // --- what is drawn

  function draw() {
    var close = element('button', { type: 'button', class: 'plain icon', 'aria-label': copy.close },
      [icon(22, ['M6 6l12 12M18 6L6 18'])])
    close.addEventListener('click', closeWindow)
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
  // nothing is said. A new one, the note of why comes first.
  function welcome(messages, why) {
    log.replaceChildren()
    if (why) log.append(note(why))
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

  // A member's identity that has lapsed is renewed and asked once more; still lapsed, member-noid.
  function recall(again) {
    var at = round
    recalled = true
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
      emptyRecall = !said
      welcome(messages)
      if (actions) openedNow()
    }, function (error) {
      if (at !== round) return
      loading = false
      if (error.status === 404) return stop()
      if (error.status === 401) {
        // It has ended: a new one, said so.
        forget()
        said = false
        return welcome([], copy.fresh)
      }
      if (error.status === 403 && error.detail === 'identity_expired' && identity && member) {
        recalled = false
        if (again) return mask('noid')
        return renewNow().then(function (renewed) {
          if (renewed && at === round) recall(true)
        })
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
    emptyRecall = false
    attempt(sentence)
    askAgain()
  }

  function attempt(sentence) {
    answering = true
    showDots()
    toBottom()
    update()
    post(sentence, false, round, null, false)
  }

  // Say `sentence`: once more with a new conversation if this one has ended,
  // unless it is that once already; again every 2 seconds while it is still
  // being answered, `since` the first time it was; once more with the
  // identity renewed if it had lapsed, unless `lapsed` is that once already.
  // A /seen on its way is waited for: the two take the same lock.
  function post(sentence, renewed, at, since, lapsed) {
    afterSeen(function () {
      return prepared(sentence, at)
    }).then(function (held) {
      return call('POST', '/messages', { credential: held, body: { message_id: sentence.id, text: sentence.words } })
    }).then(function (found) {
      if (at === round) answered(found)
    }, function (error) {
      if (at !== round || error === STALE) return
      var status = error.status
      if (status === 401 && !renewed) {
        forget()
        renew(sentence, copy.fresh)
        return post(sentence, true, at, null, lapsed)
      }
      if (status === 403 && error.detail === 'identity_expired' && identity && member) {
        if (lapsed) return halt(sentence)
        expiresAt = 0
        return post(sentence, renewed, at, since, true)
      }
      if (status === 409 && error.detail === STILL_ANSWERING) {
        var first = since === null ? Date.now() : since
        if (Date.now() - first < LONGEST) {
          waiting = setTimeout(function () {
            waiting = null
            if (at === round) post(sentence, renewed, at, first, lapsed)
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
  // Where the channel knows members, another tab's opened meanwhile is taken
  // instead, and checked first.
  function opened(at) {
    if (credential) return Promise.resolve(credential)
    if (identity) {
      var other = remembered()
      if (other) {
        switched(other)
        return Promise.reject(STALE)
      }
    }
    return call('POST', '/conversations', { body: { language: lang } }).then(function (found) {
      if (!found || typeof found.credential !== 'string' || !found.credential) throw new Error('no credential')
      // Ended meanwhile: not kept.
      if (at !== round) throw new Error('ended')
      credential = found.credential
      member = false
      remember(credential, false)
      return credential
    })
  }

  // Before a sentence where the channel knows members (5.1, 15.20): a
  // member's identity renewed when it ends within a minute; with an anonymous
  // conversation or none, a token asked for, and a member's conversation
  // opened with one. No one signed in, or the website failing, it is said as before.
  function prepared(sentence, at) {
    if (!identity) return opened(at)
    if (credential && member) {
      if (expiresAt !== null && expiresAt - Date.now() >= RENEW_BEFORE) return Promise.resolve(credential)
      return renewFor(sentence, at)
    }
    if (refused || silent) return opened(at)
    return token().then(function (answer) {
      if (at !== round) throw STALE
      return answer.token ? signIn(answer.token, sentence, at) : opened(at)
    })
  }

  function renewFor(sentence, at) {
    return token().then(function (answer) {
      if (at !== round) throw STALE
      if (answer.failed) {
        halt(sentence)
        throw STALE
      }
      return identify(answer.token).then(function (found) {
        if (at !== round) throw STALE
        expires(found)
        return credential
      }, function (error) {
        if (at !== round) throw STALE
        var status = error.status
        // Ended, or the channel turned off: as for the sentence itself.
        if (status === 401 || (status === 404 && error.detail === 'not_available')) throw error
        if (status === 409 || status === 404) {
          // Someone else, or the switch just turned off: the sentence goes too.
          if (status === 404) identity = false
          wipe()
          throw STALE
        }
        halt(sentence)
        throw STALE
      })
    })
  }

  // Signed in since: a member's conversation, and the anonymous one ended
  // once it is open, the sentence said in the new one. The token refused, or
  // today's new conversations used up with an anonymous one in hand, it is
  // said where it was, and no token is asked for again until the window is opened again.
  function signIn(given, sentence, at) {
    var other = remembered()
    if (other && other !== credential) {
      switched(other)
      throw STALE
    }
    return call('POST', '/conversations', { body: { language: lang, token: given } }).then(function (found) {
      if (at !== round) throw STALE
      if (!found || typeof found.credential !== 'string' || !found.credential) throw new Error('no credential')
      var anonymous = credential
      take(found)
      if (anonymous) {
        ended(anonymous)
        renew(sentence, copy.signed)
      }
      return credential
    }, function (error) {
      if (at !== round) throw STALE
      if ((error.status === 403 && error.detail === 'identity_refused') ||
          (credential && error.status === 429 && error.detail === 'day')) {
        refused = true
        return opened(at)
      }
      throw error
    })
  }

  // Not known who is here: the sentence back in the input, the window covered.
  function halt(sentence) {
    hideDots()
    answering = false
    clear(sentence)
    sentence.bubble.remove()
    input.value = input.value ? sentence.words + '\n' + input.value : sentence.words
    grow()
    mask('noid')
  }

  // A new conversation: the note of why, the greeting and the sentence, said again.
  function renew(sentence, why) {
    hideDots()
    chips = null
    log.replaceChildren(note(why), bubble('ai', text(config.greeting)), sentence.bubble)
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
    var given = actions && found ? cardFrom(found.action) : null
    var card = given ? placed(given) : null
    if (stay) {
      if (card) reveal(card.made)
      else toBottom()
    }
    update()
    if (actions && found && found.held === true) heldUp()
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
    masked = false
    clearTimeout(spinning)
    spinning = null
    if (shade) shade.remove()
    shade = null
    hideDots()
    if (waiting) clearTimeout(waiting)
    waiting = null
    pressing = null
    quiet()
    closeSure(false)
    log.replaceWith(element('div', { class: 'middle', role: 'alert' }, [
      element('h2', {}, [copy.off]),
      element('p', {}, [copy.off2])
    ]))
    foot.remove()
    update()
  }

  function sendable(words) {
    return !loading && !lost && !answering && !pressing && !stopped && !masked && words.trim() !== ''
  }

  function update() {
    send.disabled = !sendable(input.value)
    end.hidden = !said || stopped || masked
    greyCards()
    if (!actions) return
    schedule()
    tellSeen()
  }

  // --- confirmation cards (CHAT-TASK-220, DESIGN_INTEGRATION.md 7, 9 and 15.21)

  // A card as the server gives it, or null.
  function cardFrom(value) {
    if (!value || typeof value !== 'object' || typeof value.id !== 'string' || !value.id || typeof value.status !== 'string') return null
    return value
  }

  // Drawn at the end of the log. Its top row stays the same element, so a
  // screen reader reads out each new status.
  function drawCard(given) {
    var state = element('p', { class: 'state', role: 'status' })
    // `board` is what it is drawn as; `waiting`, that it waits for GET /actions, its buttons grey till then.
    // `expiring`, that its ten minutes are up and the server has not said it
    // expired, `timer` and `timed` what counts them; `confirmed`, pressed
    // here; `gone`, not in GET /actions any more; `told` and `seenTries`, of /seen.
    var card = {
      given: given, made: element('div', { class: 'act', role: 'group', tabindex: '-1' }, [state]), state: state,
      buttons: [], under: null, board: null, waiting: false,
      expiring: false, timer: null, timed: null, confirmed: false, gone: false, told: false, seenTries: 0
    }
    cards.push(card)
    log.append(card.made)
    paint(card, null, null, false)
    return card
  }

  // The board a status and its code are drawn with (README "哪种状态画哪张").
  function boardOf(given) {
    var status = given.status
    var code = given.code
    if (status === 'draft') return 'check'
    if (status === 'failed') return code === 'CONFLICT' ? 'changed' : 'refused'
    if (status === 'cancelled') return code === 'RISK_CHANGED' ? 'changed' : code === 'CLOSED' ? 'shut' : 'cancelled'
    if (status === 'unknown') return given.can_recheck === true ? 'unsure' : 'late'
    if (['pending', 'done', 'approved', 'rejected', 'lapsed', 'expired'].indexOf(status) !== -1) return status
    // A status the window does not know: it cannot tell what became of it.
    return 'late'
  }

  // The card drawn again in place: while `doing` a press, as `board` if one
  // is given, else as the server says; with `still` in place of the words
  // under "not sure". The focus on a button that goes moves to the card.
  function paint(card, doing, board, still) {
    var focus = document.activeElement
    var had = focus !== card.made && card.made.contains(focus)
    var given = card.given
    var turning = doing === 'confirm' || doing === 'recheck' || (!doing && !board && given.status === 'sending')
    var name = turning ? null : board || boardOf(given)
    var drawing = turning ? null : BOARDS[name]
    var top = turning ? (doing === 'recheck' ? copy.checking : copy.sending) : copy[drawing[2]]
    var under = null
    if (name === 'pending') under = given.member === true ? copy.pending2 : copy.pending3
    else if (name === 'unsure' && still) under = copy.still
    else if (drawing && drawing[3]) under = copy[drawing[3]]
    var look = turning ? (doing === 'recheck' ? 'warn' : '') : drawing[0]

    card.board = name
    card.made.className = look ? 'act ' + look : 'act'
    card.made.setAttribute('aria-label', top)
    card.state.replaceChildren(turning ? element('span', { class: 'spin' }) : icon(18, drawing[1]), top)
    while (card.made.lastChild !== card.state) card.made.lastChild.remove()
    // The business system's words, as they are: the summary pressed on, and
    // what came back after, if it says something else.
    var summary = text(given.summary)
    var result = text(given.result)
    card.made.append(element('p', { class: 'what' }, [summary]))
    if (result && result !== summary) card.made.append(element('p', { class: 'reply' }, [result]))
    if (under) card.made.append(element('p', { class: 'next' }, [under]))
    card.buttons = []
    if (name === 'check') card.buttons = [pressButton(card, 'cancel', copy.cancel, null), pressButton(card, 'confirm', copy.confirm, 'yes')]
    if (name === 'unsure') card.buttons = [pressButton(card, 'recheck', copy.recheck, 'yes')]
    if (name === 'offline') card.buttons = [pressButton(card, 'retry', copy.retry, 'yes')]
    if (card.buttons.length > 0) card.made.append(element('div', { class: 'press' }, card.buttons))
    if (name === 'late' && whatsapp) card.made.append(element('a', away(whatsapp, 'wa'), [whatsappIcon(20), copy.go]))
    timeCard(card)
    greyCard(card)
    if (had) card.made.focus()
  }

  // Its ten minutes, in the seconds the server gave with it, not by the
  // computer's clock (README "10 分钟"): at their end its buttons go grey and
  // GET /actions is asked; only the server says it expired.
  function timeCard(card) {
    if (card.timed === card.given) return
    card.timed = card.given
    clearTimeout(card.timer)
    card.timer = null
    var given = card.given
    if (given.status !== 'draft') {
      card.expiring = false
      return
    }
    var seconds = given.expires_in
    // Still given as up: grey, and asked again with the others.
    if (typeof seconds !== 'number' || (seconds <= 0 && card.expiring)) return
    card.expiring = false
    card.timer = setTimeout(function () {
      card.timer = null
      if (!card.made.isConnected) return
      card.expiring = true
      update()
      pollNow(false)
    }, Math.max(seconds, 0) * 1000)
  }

  function pressButton(card, what, words, className) {
    var made = element('button', className ? { type: 'button', class: className } : { type: 'button' }, [words])
    made.addEventListener('click', function () {
      if (what === 'retry') askNow()
      else press(card, what)
    })
    return made
  }

  // One press at a time, of any card. Confirm and Check again take the
  // buttons away and turn; Cancel only greys them. Before Confirm and Check
  // again a member's identity that ends within a minute is renewed (15.20);
  // an anonymous conversation's card asks for no token.
  function press(card, what) {
    if (!pressable() || !card.made.isConnected || card.expiring) return
    var at = round
    pressing = card
    if (what !== 'cancel') card.confirmed = true
    cards.forEach(unwarn)
    if (what !== 'cancel') paint(card, what, null, false)
    update()
    askAgain()
    var renewing = what !== 'cancel' && identity && member && !(expiresAt !== null && expiresAt - Date.now() >= RENEW_BEFORE)
    if (!renewing) return pressOn(card, what, at, false)
    renewNow().then(function (renewed) {
      if (at !== round) return
      if (renewed) pressOn(card, what, at, false)
      else letGo(card)
    })
  }

  // The press sent; once more, the same press, with the identity renewed if
  // the server says it lapsed, unless `lapsed` is that once already. A
  // /seen on its way is waited for, as for a sentence.
  function pressOn(card, what, at, lapsed) {
    var path = '/actions/' + encodeURIComponent(card.given.id) + (what === 'cancel' ? '/cancel' : '/confirm')
    afterSeen(function () {
      return call('POST', path, { credential: credential, body: {} })
    }).then(function (found) {
      if (at !== round) return
      var given = found ? cardFrom(found.action) : null
      if (!given || given.id !== card.given.id) return unanswered(card, what, at, null)
      pressing = null
      card.given = given
      card.waiting = false
      // Checked again and not through: "still" under it.
      paint(card, null, null, what === 'recheck' && !!found.not_through)
      update()
    }, function (error) {
      if (at !== round) return
      var status = error.status
      if (status === 403 && error.detail === 'identity_expired' && identity && member) {
        // The card as it was, its buttons grey, until a token comes; none, member-noid.
        paint(card, null, null, false)
        if (lapsed) {
          letGo(card)
          return mask('noid')
        }
        expiresAt = 0
        return renewNow().then(function (renewed) {
          if (at !== round) return
          if (renewed) pressOn(card, what, at, true)
          else letGo(card)
        })
      }
      if (status === 401) return endedPress()
      if (status === 404 && error.detail !== 'no_such_action') return stop()
      unanswered(card, what, at, error)
    })
  }

  // The press given up: the card as the server last said.
  function letGo(card) {
    pressing = null
    if (card.made.isConnected) paint(card, null, null, false)
    update()
  }

  // Not answered as it should be (README "按了没有正常答复"). It is said not
  // to have gone through only where the server says so: 503 busy or
  // unavailable, 409 answering_another, 429. Otherwise Check again is still
  // not sure, and Confirm and Cancel ask GET /actions what became of the
  // card: not there, a Confirm is past telling and a Cancel's card goes; not
  // answered, a Confirm is "no connection" and a Cancel was not cancelled.
  function unanswered(card, what, at, error) {
    var status = error ? error.status : 0
    var code = error ? error.detail : null
    var missing = status === 404
    var notThrough = (status === 503 && (code === 'busy' || code === 'unavailable')) || (status === 409 && code === 'answering_another')
    if (what === 'recheck' && !missing) return settled(card, 'unsure', true, null)
    if (what === 'cancel' && !missing && (notThrough || status === 429)) return settled(card, null, false, notCancelled())
    if (what === 'confirm' && notThrough) return settled(card, null, false, trouble([copy.notsent], true))
    if (what === 'confirm' && status === 429 && code === 'minute') return settled(card, null, false, trouble([copy.slowcard], true))
    if (what === 'confirm' && status === 429 && code === 'day') return settled(card, null, false, limited())
    listed(true).then(function (list) {
      if (at !== round) return
      var now = inList(list, card.given.id)
      if (!now && what === 'cancel') {
        pressing = null
        unwarn(card)
        dropped.push(card.given.id)
        card.made.remove()
        return update()
      }
      if (!now) {
        card.gone = true
        return settled(card, 'late', false, null)
      }
      card.given = now
      settled(card, null, false, what === 'cancel' && now.status === 'draft' ? notCancelled() : null)
    }, function () {
      if (at !== round) return
      if (what === 'cancel') return settled(card, null, false, notCancelled())
      if (what === 'recheck') return settled(card, 'unsure', true, null)
      // Asked again with the cards waiting for a result.
      card.waiting = true
      settled(card, 'offline', false, null)
    })
  }

  // The press over: the card drawn again, and what is to be under it.
  function settled(card, board, still, under) {
    pressing = null
    paint(card, null, board, still)
    if (under) {
      card.under = under
      card.made.after(under)
    }
    update()
  }

  function notCancelled() {
    return trouble([copy.notcancelled], true)
  }

  // Today's limit, under the card as under a sentence.
  function limited() {
    var full = element('div', { class: 'full', role: 'alert' }, [element('p', {}, [copy.limit])])
    if (whatsapp) full.append(element('a', away(whatsapp, 'wa'), [whatsappIcon(20), copy.go]))
    return full
  }

  // The conversation ended (401): a new one, said so, as for a sentence. A
  // member's cards with no result yet are drawn again, asked for in a new
  // conversation of theirs.
  function endedPress() {
    var was = identity && member
    pressing = null
    forget()
    said = false
    retryable = null
    quiet()
    welcome([], copy.fresh)
    if (!was) return
    var at = round
    token().then(function (answer) {
      if (at !== round || credential || !answer.token) return null
      return call('POST', '/conversations', { body: { language: lang, token: answer.token } }).then(function (found) {
        if (at !== round || credential || !found || typeof found.credential !== 'string' || !found.credential) return null
        take(found)
        return listed(true).then(function (list) {
          if (at !== round) return
          list.forEach(function (given) {
            if (UNFINISHED.indexOf(given.status) !== -1 && !find(given.id)) drawCard(given)
          })
          update()
        })
      })
    }).catch(function () {
      // Not opened, or not asked: nothing said, as for any GET /actions.
    })
  }

  // The same card given again is drawn again at the bottom, not twice.
  function placed(given) {
    var card = find(given.id)
    if (!card) return drawCard(given)
    card.given = given
    card.waiting = false
    paint(card, null, null, false)
    log.append(card.made)
    if (card.under) log.append(card.under)
    return card
  }

  function find(id) {
    for (var i = 0; i < cards.length; i++) {
      if (cards[i].made.isConnected && cards[i].given.id === id) return cards[i]
    }
    return null
  }

  function inList(list, id) {
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i]
    return null
  }

  // A reply held up by a card before it (C-3): the cards sending or not sure
  // moved to the bottom as GET /actions has them, and those not drawn drawn;
  // until it answers, the ones drawn are grey.
  function heldUp() {
    moving = true
    cards.forEach(function (card) {
      if (card.given.status === 'sending' || card.given.status === 'unknown') card.waiting = true
    })
    update()
    askAgain()
  }

  // GET /actions; a new one if `fresh`, else the one on its way if there is.
  // Only one is on its way at a time: a new one is asked once that answers.
  // `polled` if it is the window keeping itself up to date, which draws the
  // cards it did not have.
  function listed(fresh, polled) {
    if (listing && listing.at === round) {
      if (!fresh) return listing.promise
      var next = function () { return listed(true, polled) }
      return listing.promise.then(next, next)
    }
    var entry = { at: round, opening: !!polled && openingAsk }
    if (entry.opening) openingAsk = false
    entry.promise = call('GET', '/actions', { credential: credential }).then(function (found) {
      if (listing === entry) listing = null
      if (!found || !Array.isArray(found.actions)) throw new Error('no list')
      var list = found.actions.map(function (value) { return cardFrom(value) }).filter(Boolean)
      if (entry.at === round) apply(list, !!polled, entry.opening)
      return list
    }, function (error) {
      if (listing === entry) listing = null
      // The opening's news is for the next one that is answered.
      if (entry.opening && entry.at === round) openingAsk = true
      throw error
    })
    listing = entry
    return entry.promise
  }

  // The cards on the page drawn again where GET /actions says something else
  // of them, the one being pressed let be. Not in it: a "no connection" is
  // past telling; a card whose ten minutes are up is too if it was confirmed
  // here, else it goes, with no word (15.21). Where `polled`, the cards it
  // has that are not on the page are drawn at the end if they have not been
  // seen, or, at an opening of a conversation read back with nothing said in
  // it, even if they have; at an opening "news" comes before the team's results.
  function apply(list, polled, opening) {
    var stay = pinned
    var last = null
    cards.forEach(function (card) {
      if (!card.made.isConnected || card === pressing) return
      var now = inList(list, card.given.id)
      if (now) {
        var changed = card.waiting || !same(card.given, now)
        card.waiting = false
        card.given = now
        card.gone = false
        if (changed) paint(card, null, null, false)
        else timeCard(card)
        return
      }
      if (card.waiting) {
        card.waiting = false
        card.gone = card.board === 'offline'
        paint(card, null, card.gone ? 'late' : null, false)
      } else if (card.expiring && card.confirmed) {
        card.expiring = false
        card.gone = true
        paint(card, null, 'late', false)
      } else if (card.expiring) {
        dropped.push(card.given.id)
        unwarn(card)
        card.made.remove()
      }
    })
    if (moving) {
      moving = false
      list.forEach(function (given) {
        if (given.status === 'sending' || given.status === 'unknown') last = placed(given)
      })
    }
    var first = null
    if (polled) {
      var everySeen = opening && emptyRecall
      var news = null
      list.forEach(function (given) {
        if (find(given.id) || dropped.indexOf(given.id) !== -1) return
        if (given.seen === true && !everySeen) return
        if (opening && !news && given.seen !== true && NEWS.indexOf(given.status) !== -1) {
          news = note(copy.news)
          log.append(news)
          if (!first) first = news
          if (chips) chips.remove()
          chips = null
        }
        var card = drawCard(given)
        if (!first) first = card.made
      })
    }
    if (stay && (first || last)) reveal(first || last.made)
    update()
  }

  function same(one, other) {
    return FIELDS.every(function (name) { return one[name] === other[name] })
  }

  function waitedFor() {
    return moving || cards.some(function (card) { return card.waiting && card.made.isConnected })
  }

  // --- keeping up to date (CHAT-TASK-222, 15.21)

  function ticks() {
    return window.performance.now()
  }

  function visible() {
    return document.visibilityState !== 'hidden'
  }

  // The window open and shown, with a conversation, on a channel with actions.
  function looking() {
    return actions && !!credential && !masked && !shut && !closedAway && !stopped && visible()
  }

  function polling() {
    return looking() && !pollHalted
  }

  // How long till GET /actions is asked again: the quickest of the cards
  // waiting for a result, or null where none does.
  function interval() {
    var wait = moving ? LIST_AGAIN : null
    cards.forEach(function (card) {
      if (!card.made.isConnected || card === pressing || card.gone) return
      var status = card.given.status
      var every = null
      if (status === 'sending') every = SENDING_AGAIN
      else if (status === 'pending' || status === 'unknown' || card.expiring || card.waiting || card.board === 'offline' || card.board === 'unsure') every = LIST_AGAIN
      if (every !== null && (wait === null || every < wait)) wait = every
    })
    return wait
  }

  // The next time asked, kept if it is due sooner; none once the half hour
  // would be full by then, as it is not asked when it is.
  function schedule() {
    if (!polling()) return unschedule()
    if (listing && listing.at === round) return
    if (pollWanted) {
      pollWanted = false
      return pollNow(false)
    }
    var wait = interval()
    if (wait === null || ticks() - pollSince + wait >= LIST_LONGEST) return unschedule()
    var due = ticks() + wait
    if (pollTimer && pollDue <= due) return
    unschedule()
    pollDue = due
    pollTimer = setTimeout(function () {
      pollTimer = null
      pollNow(false)
    }, wait)
  }

  function unschedule() {
    clearTimeout(pollTimer)
    pollTimer = null
  }

  // GET /actions asked now, as an opening's if `opening`; with one on its way, once that answers.
  function pollNow(opening) {
    if (!polling() || (!opening && ticks() - pollSince >= LIST_LONGEST)) return
    if (opening) openingAsk = true
    if (listing && listing.at === round) {
      pollWanted = true
      return
    }
    unschedule()
    var at = round
    listed(false, true).then(function () {}, function (error) {
      if (at === round) pollFailed(error)
    }).then(function () {
      if (at === round) schedule()
    })
  }

  // Never a word of it (15.21). Ended or turned off: nothing more asked till
  // the next sentence, press or opening, the page as it is. An identity
  // lapsed: renewed and asked again, or covered. The rest: asked next time.
  function pollFailed(error) {
    var status = error && error.status
    if (status === 401 || status === 404) {
      pollHalted = true
      pollWanted = false
    } else if (status === 403 && error.detail === 'identity_expired' && identity && member) {
      pollHalted = true
      expiresAt = 0
      var at = round
      renewNow().then(function (renewed) {
        if (!renewed || at !== round) return
        pollHalted = false
        pollNow(false)
      })
    }
  }

  // The window opened, or its tab shown again: asked at once, the half hour
  // counted afresh, and /seen tried again for the cards it gave up on.
  function openedNow() {
    pollSince = ticks()
    pollHalted = false
    cards.forEach(function (card) { card.seenTries = 0 })
    pollNow(true)
    tellSeen()
  }

  // A sentence or a press: the half hour counted afresh; asked at once if
  // something waits for it, else at the next turn.
  function askAgain() {
    pollSince = ticks()
    pollHalted = false
    if (waitedFor()) pollNow(false)
    else schedule()
  }

  // "No connection"'s Try again, there at any time.
  function askNow() {
    if (!pressable()) return
    cards.forEach(unwarn)
    askAgain()
  }

  function tabTurned() {
    if (!input) return
    if (!visible()) return update()
    if (!closedAway && !shut && !masked && !stopped) openedNow()
  }

  // /seen (15.21): a card with a result, drawn in the open window and not
  // seen yet, told so; one at a time, and none while a sentence or a press is
  // answered. Not answered, or busy, told again 3 seconds on, five times in
  // all, then at the next opening; an identity lapsed, renewed first; 401,
  // 404 and the rest, not again.
  function tellSeen() {
    if (seeing || seenTimer || seenPaused || answering || pressing || !looking()) return
    var card = null
    for (var i = 0; i < cards.length && !card; i++) {
      var each = cards[i]
      if (each.made.isConnected && !each.told && each.seenTries < SEEN_TRIES && each.given.seen !== true &&
          SEEN.indexOf(each.given.status) !== -1) card = each
    }
    if (!card) return
    var at = round
    var entry = {}
    card.seenTries++
    // Told, the card stays as it is drawn: GET /actions says what becomes of it.
    entry.promise = call('POST', '/actions/' + encodeURIComponent(card.given.id) + '/seen', { credential: credential, body: {} }).then(function () {
      if (seeing === entry) seeing = null
      if (at !== round) return
      card.told = true
      update()
    }, function (error) {
      if (seeing === entry) seeing = null
      if (at !== round) return
      var status = error.status
      if (status === 403 && error.detail === 'identity_expired' && identity && member) {
        seenPaused = true
        expiresAt = 0
        renewNow().then(function () {
          seenPaused = false
          if (at === round) update()
        })
        return
      }
      if (typeof status !== 'number' || status === 409 || status === 429 || status >= 500) {
        if (card.seenTries < SEEN_TRIES) {
          seenTimer = setTimeout(function () {
            seenTimer = null
            if (at === round) tellSeen()
          }, SEEN_AGAIN)
        }
      } else {
        card.told = true
      }
      update()
    })
    seeing = entry
  }

  // `next` once the /seen on its way has answered, not those after it; with
  // none on its way, at once, as before there were any.
  function afterSeen(next) {
    var on = seeing
    if (!on) return next()
    var go = function () { return next() }
    return on.promise.then(go, go)
  }

  function quiet() {
    unschedule()
    listing = null
    moving = false
    pollWanted = false
    openingAsk = false
    clearTimeout(seenTimer)
    seenTimer = null
    seeing = null
    seenPaused = false
  }

  // The red words under a card go at the next press of any.
  function unwarn(card) {
    if (card.under) card.under.remove()
    card.under = null
  }

  function pressable() {
    return !loading && !lost && !answering && !pressing && !stopped && !masked
  }

  // Every card's buttons grey while a sentence or a press is being answered;
  // a card's own while it waits for GET /actions, but "no connection"'s Try
  // again, and once its ten minutes are up.
  function greyCards() {
    cards = cards.filter(function (card) {
      if (card.made.isConnected) return true
      clearTimeout(card.timer)
      return false
    })
    cards.forEach(greyCard)
  }

  function greyCard(card) {
    var grey = !pressable() || card.expiring || (card.waiting && card.board !== 'offline')
    var focus = document.activeElement
    card.buttons.forEach(function (made) { made.disabled = grey })
    if (grey && card.buttons.indexOf(focus) !== -1) card.made.focus()
  }

  // A card just drawn: its top in sight, and all of it, buttons too, if it fits.
  function reveal(made) {
    toBottom()
    var over = made.getBoundingClientRect().top - log.getBoundingClientRect().top - parseFloat(getComputedStyle(log).paddingTop)
    if (over < 0) log.scrollTop += over
    pinned = atBottom()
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
    drop(true)
    if (!touch()) input.focus()
  }

  // The conversation let go and the welcome drawn; the server told it is
  // ended if `tellServer`, as it is not for another tab's.
  function drop(tellServer) {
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
    recalled = true
    pressing = null
    emptyRecall = false
    dropped = []
    quiet()
    welcome([])
    if (was && tellServer) ended(was)
  }

  function ended(was) {
    call('POST', '/conversations/end', { credential: was, body: {} }).catch(function () {})
  }

  // --- who is here (DESIGN_INTEGRATION.md 5.2 and 15.20)

  // The conversation and the input hidden, not covered, so nothing reads them
  // out; in their place "checking" after a moment, "noid" with Try again, or
  // nothing while the window is closed. The focus is on the window itself.
  function mask(kind) {
    if (stopped) return
    masked = true
    clearTimeout(spinning)
    spinning = null
    closeSure(false)
    if (shade) shade.remove()
    shade = null
    log.hidden = true
    foot.hidden = true
    var focus = document.activeElement
    if (focus && focus !== document.body && frame.contains(focus)) focus.blur()
    if (kind === 'verify') {
      spinning = setTimeout(function () {
        spinning = null
        shaded(element('div', { class: 'middle', role: 'status' }, [element('div', { class: 'spin' }), element('p', {}, [copy.verify])]))
      }, SPIN_AFTER)
    } else if (kind === 'noid') {
      var retry = element('button', { type: 'button', class: 'chip' }, [copy.retry])
      retry.addEventListener('click', retryIdentity)
      shaded(element('div', { class: 'middle', role: 'alert' }, [element('h2', {}, [copy.noid]), element('p', {}, [copy.noid2]), retry]))
    }
    update()
  }

  function shaded(made) {
    shade = made
    log.before(made)
  }

  // Never while the window is closed: it is checked again when it is opened.
  function unmask() {
    if (!masked || shut) return
    masked = false
    clearTimeout(spinning)
    spinning = null
    if (shade) shade.remove()
    shade = null
    log.hidden = false
    foot.hidden = false
    if (pinned) toBottom()
    update()
    if (document.hasFocus()) refocus()
  }

  // Shown once checked; the conversation read back if it is not yet, and its
  // cards asked for once it is.
  function shown() {
    var reading = !!credential && !recalled
    unmask()
    if (reading) recall()
    closedAway = false
    if (!reading && actions) openedNow()
  }

  // Opened: covered, a token asked for, and 15.20's table.
  function check(retried) {
    var at = ++checks
    mask('verify')
    token().then(function (answer) {
      if (at !== checks) return
      if (!credential) return answer.token && !refused ? join(answer.token, at, null) : shown()
      // A website that never answers is no one signed in, for an anonymous conversation.
      if (answer.failed && (member || !answer.silent)) return mask('noid')
      verify(answer.failed ? null : answer.token, at, retried)
    })
  }

  function verify(given, at, retried) {
    identify(given).then(function (found) {
      if (at !== checks) return
      expires(found)
      shown()
    }, function (error) {
      if (at !== checks) return
      var status = error.status
      var code = error.detail
      if (status === 404 && code === 'not_available') return stop()
      // The switch just turned off: no members on this page from now on.
      if (status === 404) {
        identity = false
        if (member) wipe()
        return shown()
      }
      if (given !== null && (status === 409 || status === 401)) {
        // Whoever had this one, another is here now.
        if (member) {
          wipe()
          return join(given, at, null)
        }
        if (status === 401) forget()
        return join(given, at, status === 409 ? 'kept' : 'gone')
      }
      if (given !== null && status === 403 && code === 'identity_refused') {
        if (!member) {
          refused = true
          return verify(null, at, retried)
        }
        // Still refused after Try again: no way on but to start afresh.
        if (retried) {
          wipe()
          return shown()
        }
      }
      if (given === null && status === 409) {
        wipe()
        return shown()
      }
      if (given === null && status === 401) {
        if (member) wipe()
        else afresh()
        return shown()
      }
      mask('noid')
    })
  }

  // A member's conversation opened at the opening with `given`. `anonymous`
  // is what became of the anonymous one in hand: 'kept', 'gone', or null for
  // none. Another tab's opened meanwhile is taken instead, and checked.
  function join(given, at, anonymous) {
    var other = remembered()
    if (other && other !== credential) {
      adopt(other)
      return verify(given, at, false)
    }
    call('POST', '/conversations', { body: { language: lang, token: given } }).then(function (found) {
      if (at !== checks) return
      if (!found || typeof found.credential !== 'string' || !found.credential) return missed(anonymous)
      var before = credential
      drop(false)
      take(found)
      if (before) ended(before)
      if (anonymous) welcome([], copy.signed)
      shown()
    }, function (error) {
      if (at !== checks) return
      if (error.status === 404 && error.detail === 'not_available') return stop()
      if (error.status === 403 && error.detail === 'identity_refused') refused = true
      missed(anonymous)
    })
  }

  // Not opened: as no one signed in, the anonymous one as it was if it is still there.
  function missed(anonymous) {
    if (anonymous === 'gone') afresh()
    shown()
  }

  function take(found) {
    credential = found.credential
    member = true
    remember(credential, true)
    expires(found)
  }

  function adopt(other) {
    drop(false)
    credential = other
    member = storedMember()
    recalled = false
    log.replaceChildren()
  }

  // Someone else, no one, or logged out: the conversation and what was typed
  // go, with no word of why.
  function wipe() {
    drop(true)
    input.value = ''
    grow()
    update()
  }

  // Ended, for the same visitor: a new one, said so.
  function afresh() {
    drop(false)
    welcome([], copy.fresh)
  }

  // While the window is open: renewed as its identity ends, or once asked
  // for with it lapsed. Resolves true if it was, with what follows done if not.
  function renewNow() {
    var at = round
    return token().then(function (answer) {
      if (at !== round) return false
      if (answer.failed) return noid()
      return identify(answer.token).then(function (found) {
        if (at !== round) return false
        expires(found)
        unmask()
        return true
      }, function (error) {
        if (at !== round) return false
        var status = error.status
        if (status === 404 && error.detail === 'not_available') {
          stop()
        } else if (status === 404 || status === 409) {
          if (status === 404) identity = false
          wipe()
          unmask()
        } else if (status === 401) {
          afresh()
          unmask()
        } else {
          noid()
        }
        return false
      })
    })
  }

  function noid() {
    mask('noid')
    return false
  }

  function expires(found) {
    clearTimeout(expiry)
    expiry = null
    var seconds = found && typeof found.expires_in === 'number' ? found.expires_in : null
    expiresAt = seconds === null ? null : Date.now() + seconds * 1000
    if (seconds !== null) expiry = setTimeout(lapse, seconds * 1000)
  }

  // Its identity ends: asked for again while the window is open; hidden, when it is opened.
  function lapse() {
    expiry = null
    if (identity && member && !shut && !masked && !stopped) renewNow()
  }

  // Try again: the config first, as the channel may not know members any more.
  function retryIdentity() {
    var at = ++checks
    mask('verify')
    call('GET', '/config', { query: { lang: lang } }).then(function (found) {
      if (at !== checks) return
      if (found && found.identity === true) return check(true)
      identity = false
      if (member) wipe()
      shown()
    }, function () {
      if (at === checks) mask('noid')
    })
  }

  function identify(given) {
    return call('POST', '/identity', { credential: credential, body: { token: given } })
  }

  // The website's token, through the loader: { token } with a string or null
  // for no one, or { failed }, `silent` too if nothing came in TOKEN_WAIT.
  // One asked for at a time; never kept, never logged.
  function token() {
    if (asking) return asking.promise
    if (silent || window.parent === window) return Promise.resolve({ failed: true, silent: true })
    var entry = { id: uuid() }
    entry.promise = new Promise(function (resolve) {
      entry.timer = setTimeout(function () {
        if (asking !== entry) return
        asking = null
        silent = true
        resolve({ failed: true, silent: true })
      }, TOKEN_WAIT)
      entry.done = function (answer) {
        clearTimeout(entry.timer)
        asking = null
        resolve(answer)
      }
    })
    asking = entry
    window.parent.postMessage({ type: TOKEN_REQUEST, id: entry.id }, '*')
    return entry.promise
  }

  function tokenFrom(data) {
    if (data.failed === true) return { failed: true }
    if (data.token === null) return { token: null }
    if (typeof data.token === 'string' && data.token) return { token: data.token }
    return { failed: true }
  }

  // Only the website the window is in, and only where the channel knows members.
  function heard(event) {
    var data = event.data
    if (window.parent === window || event.source !== window.parent) return
    if (!data || typeof data !== 'object') return
    // Where the channel knows no members, "opened" is only for the cards.
    if (!identity) {
      if (actions && data.type === OPENED) cameBack()
      return
    }
    if (data.type === OPENED) reopened()
    else if (data.type === LOGOUT) loggedOut()
    else if (data.type === TOKEN && asking && data.id === asking.id) asking.done(tokenFrom(data))
  }

  // Closed by the window: covered at once, not when it is opened again.
  function closeWindow() {
    // Nothing asked of GET /actions until it is opened again.
    closedAway = true
    unschedule()
    if (identity && !stopped) {
      shut = true
      checks++
      mask(false)
    }
    tell(CLOSE)
  }

  // Shown again, once for each close: told so, or given the focus by a loader that does not tell.
  function reopened() {
    if (!shut) return
    shut = false
    refused = false
    silent = false
    check(false)
  }

  function loggedOut() {
    checks++
    if (asking) clearTimeout(asking.timer)
    asking = null
    wipe()
    shown()
  }

  // Another tab's credential: the screen cleared, and the one there now checked; none, the welcome.
  function storageChanged(event) {
    if (!identity || (event.key !== storageKey && event.key !== null)) return
    var now = remembered()
    if (now !== credential) switched(now)
  }

  function switched(now) {
    checks++
    if (now) mask('verify')
    drop(false)
    input.value = ''
    grow()
    if (now) {
      credential = now
      member = storedMember()
      recalled = false
      log.replaceChildren()
    }
    if (shut) return mask(false)
    if (now) check(false)
    else shown()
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
  // Closed by the window, a loader that does not say "opened" shows it with this focus.
  function focused(event) {
    if (event.target !== window || !input) return
    var again = closedAway
    closedAway = false
    if (shut) return reopened()
    if (masked) return
    if (again && actions) openedNow()
    refocus()
  }

  // Opened again where the channel knows no members: told so or given the
  // focus, whichever comes first.
  function cameBack() {
    if (!closedAway) return
    closedAway = false
    openedNow()
  }

  function refocus() {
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
    else closeWindow()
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

  // Whether it is a member's goes first, so another tab reads the two together.
  function remember(value, isMember) {
    try {
      if (isMember) window.localStorage.setItem(storageKey + MEMBER, '1')
      else window.localStorage.removeItem(storageKey + MEMBER)
      window.localStorage.setItem(storageKey, value)
    } catch (error) {
      // Not allowed: kept in memory only, and a reload is a new conversation.
    }
  }

  function storedMember() {
    try {
      return window.localStorage.getItem(storageKey + MEMBER) === '1'
    } catch (error) {
      return member
    }
  }

  // What is kept goes only if it is this one: another tab may have put its own there.
  function forget() {
    var was = credential
    credential = null
    member = false
    expiresAt = null
    clearTimeout(expiry)
    expiry = null
    try {
      if (window.localStorage.getItem(storageKey) !== was) return
      window.localStorage.removeItem(storageKey)
      window.localStorage.removeItem(storageKey + MEMBER)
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

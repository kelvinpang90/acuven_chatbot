/*
 * The web chat on a website: the button and the window's frame (CHAT-TASK-170).
 *
 * docs/product/DESIGN_WEB_CHAT.md W-1, W-7 and 5.3; what it looks like is the
 * part of docs/design/web-chat/README.md that is loader.js's, its words COPY.md.
 * Written by hand and served as it is: no build.
 *
 * Until the button is pressed nothing is asked of anyone. Pressed, it draws
 * "opening", then makes the iframe, and lays it over only when the window
 * says it is ready; ten seconds without that, the iframe is taken away and
 * "not available" shown, and whatever comes from it later is ignored. Closed
 * then, the next press tries again. A window that was ready is only hidden
 * when closed, so its conversation stays.
 *
 * Only its own iframe on the origin this script came from is listened to:
 * ready, close, and a request for a token (DESIGN_INTEGRATION.md 15.20). The
 * commands a website queues in `AcuvenChat.q`, before this runs or after, are
 * done in order: `identityProvider` gives the function a token is asked of,
 * the later one in place of the earlier; `logout` tells the window, and no
 * token asked for before it is given. A token goes only to the window, on
 * that origin, and is never kept or logged. A window that was ready and is
 * opened again is told so before it is shown.
 *
 * Everything is in a shadow root styled by a constructed style sheet, never a
 * <style>, which a website's CSP may not allow.
 */
(function () {
  'use strict'

  var READY = 'acuven-chat:ready'
  var CLOSE = 'acuven-chat:close'
  var OPENED = 'acuven-chat:opened'
  var TOKEN_REQUEST = 'acuven-chat:token-request'
  var TOKEN = 'acuven-chat:token'
  var LOGOUT = 'acuven-chat:logout'
  // How long the window has to say it is ready.
  var WAIT_MS = 10000
  // How long the website's function has to give a token.
  var TOKEN_MS = 5000
  // From this width the window is a panel in the corner; narrower, the whole screen.
  var WIDE = '(min-width: 600px)'
  // A visual viewport this much shorter than the window has a keyboard under it.
  var KEYBOARD_PX = 80
  var SVG = 'http://www.w3.org/2000/svg'

  var COPY = {
    en: {
      launch: 'Chat with us',
      opening: 'Opening chat…',
      off: 'Chat isn’t available right now',
      off2: 'Please try again later.',
      close: 'Close chat'
    },
    zh: {
      launch: '在线咨询',
      opening: '正在打开…',
      off: '在线咨询暂时用不了',
      off2: '请稍后再试。',
      close: '关闭窗口'
    },
    ms: {
      launch: 'Sembang dengan kami',
      opening: 'Membuka sembang…',
      off: 'Sembang tidak tersedia buat masa ini',
      off2: 'Sila cuba lagi nanti.',
      close: 'Tutup sembang'
    }
  }

  var CSS = [
    ':host { all: initial; }',
    '*, *::before, *::after { box-sizing: border-box; }',
    '[hidden] { display: none !important; }',
    '.launch, .wc { font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif; color-scheme: light; }',
    'button { margin: 0; font: inherit; color: inherit; cursor: pointer; }',
    ':focus-visible { outline: 3px solid #1e6bfe; outline-offset: 2px; }',
    '.launch { position: fixed; z-index: 2147483000; right: calc(24px + env(safe-area-inset-right, 0px)); bottom: calc(24px + env(safe-area-inset-bottom, 0px)); display: flex; align-items: center; gap: 10px; height: 56px; padding: 0 22px 0 18px; border: 0; border-radius: 28px; background: #1557e0; color: #ffffff; font-weight: 600; font-size: 16px; box-shadow: 0 6px 24px rgba(0, 0, 0, 0.35); }',
    '.launch svg { flex: none; }',
    '.wc { position: fixed; z-index: 2147483000; right: 24px; bottom: 24px; width: 400px; height: 660px; max-height: calc(100vh - 48px); max-height: calc(100dvh - 48px); display: flex; flex-direction: column; background: #ffffff; color: #0f1b33; border-radius: 16px; overflow: hidden; box-shadow: 0 12px 48px rgba(0, 0, 0, 0.4); }',
    '.in { position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; }',
    '.head { display: flex; align-items: center; gap: 10px; padding: 8px 8px 8px 16px; border-bottom: 1px solid #d8e2f1; }',
    '.who { flex: 1; min-width: 0; }',
    '.close { width: 44px; height: 44px; padding: 0; display: grid; place-items: center; border: 0; border-radius: 8px; background: none; color: #4d5d7a; }',
    '.middle { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px; padding: 32px; text-align: center; }',
    '.middle h2 { margin: 0; font-size: 18px; font-weight: 700; line-height: 1.5; }',
    '.middle p { margin: 0; color: #4d5d7a; }',
    '.spin { width: 28px; height: 28px; border: 3px solid #d8e2f1; border-top-color: #1557e0; border-radius: 50%; animation: wc-spin 0.9s linear infinite; }',
    '@keyframes wc-spin { to { transform: rotate(360deg); } }',
    'iframe { position: absolute; inset: 0; display: block; width: 100%; height: 100%; border: 0; background: #ffffff; color-scheme: light; }',
    'iframe.pending { visibility: hidden; }',
    // Narrower than a panel: the whole screen, clear of the notch and the home bar,
    // and as tall as the visual viewport, so a keyboard does not cover it.
    '@media not all and (min-width: 600px) {',
    '  .launch { right: calc(16px + env(safe-area-inset-right, 0px)); bottom: calc(16px + env(safe-area-inset-bottom, 0px)); width: 56px; padding: 0; justify-content: center; }',
    '  .launch span { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }',
    '  .wc { top: var(--wc-top, 0px); right: 0; bottom: auto; left: 0; width: auto; height: var(--wc-height, 100%); max-height: none; border-radius: 0; box-shadow: none; padding: env(safe-area-inset-top, 0px) env(safe-area-inset-right, 0px) env(safe-area-inset-bottom, 0px) env(safe-area-inset-left, 0px); }',
    '  .wc.keys { padding-bottom: 0; }',
    '}',
    '@media (prefers-reduced-motion: reduce) { .spin { animation: none; } }'
  ].join('\n')

  var script = document.currentScript || findScript()
  if (!script) return
  var siteKey = script.getAttribute('data-site-key')
  if (!siteKey) return
  if (typeof CSSStyleSheet !== 'function' || !('replaceSync' in CSSStyleSheet.prototype) ||
      !('adoptedStyleSheets' in Document.prototype) || !Element.prototype.attachShadow) return

  // Put on the page twice, the second one draws nothing.
  var api = window.AcuvenChat
  if (!api || typeof api !== 'object') api = window.AcuvenChat = {}
  if (api.loaded) return
  api.loaded = true

  var origin = new URL(script.src, location.href).origin
  var frameAddress = origin + '/widget/v1/frame'
  var wide = window.matchMedia(WIDE)

  var lang = language()
  var copy = COPY[lang]
  var isOpen = false
  // The iframe of the window being opened or open, and whether it said it is ready.
  var frame = null
  var ready = false
  var timer = null
  // Where the website was scrolled to while the window covers it.
  var held = null
  // The website's function that gives a token; counted up at logout: a token
  // asked for before it is not given, nor one to an iframe gone since.
  var provider = null
  var asked = 0

  var launch, launchText, panel, inner, head, closeButton, middle

  takeCommands(api)
  if (document.body) mount()
  else document.addEventListener('DOMContentLoaded', mount)

  function findScript() {
    var found = document.querySelectorAll('script[src][data-site-key]')
    for (var i = 0; i < found.length; i++) {
      if (/\/widget\/v1\/loader\.js(?:[?#]|$)/.test(found[i].src)) return found[i]
    }
    return null
  }

  function takeCommands(api) {
    var queue = api.q
    if (!queue || typeof queue !== 'object') queue = api.q = []
    var before = Array.isArray(queue) ? queue.slice() : []
    if (Array.isArray(queue)) queue.length = 0
    queue.push = function () {
      for (var i = 0; i < arguments.length; i++) command(arguments[i])
      return 0
    }
    before.forEach(command)
  }

  function command(item) {
    if (!Array.isArray(item)) return
    if (item[0] === 'identityProvider' && typeof item[1] === 'function') provider = item[1]
    else if (item[0] === 'logout') {
      asked++
      if (frame) tellFrame({ type: LOGOUT })
    }
  }

  // To the window only, and only on the origin this script came from.
  function tellFrame(data) {
    if (frame && frame.contentWindow) frame.contentWindow.postMessage(data, origin)
  }

  // The website's function asked: a string is the token; nothing, null or no
  // string at all is no one signed in; a throw, five seconds, or anything else, failed.
  function give(id) {
    var at = asked
    var asker = frame
    var done = false
    var timer = setTimeout(function () { answer({ failed: true }) }, TOKEN_MS)
    function answer(given) {
      if (done) return
      done = true
      clearTimeout(timer)
      if (at !== asked || frame !== asker) return
      var data = { type: TOKEN, id: id }
      for (var name in given) data[name] = given[name]
      tellFrame(data)
    }
    var found
    try {
      found = provider ? provider() : null
    } catch (error) {
      return answer({ failed: true })
    }
    Promise.resolve(found).then(function (token) {
      if (token === null || token === undefined || token === '') answer({ token: null })
      else if (typeof token === 'string') answer({ token: token })
      else answer({ failed: true })
    }, function () {
      answer({ failed: true })
    })
  }

  // data-lang, else the page's <html lang>, by its first part only; else English.
  function language() {
    var tags = [script.getAttribute('data-lang'), document.documentElement.getAttribute('lang')]
    for (var i = 0; i < tags.length; i++) {
      var first = String(tags[i] || '').trim().split(/[-_]/)[0].toLowerCase()
      if (Object.prototype.hasOwnProperty.call(COPY, first)) return first
    }
    return 'en'
  }

  function element(tag, attributes, children) {
    var made = document.createElement(tag)
    for (var name in attributes) made.setAttribute(name, attributes[name])
    for (var i = 0; children && i < children.length; i++) made.append(children[i])
    return made
  }

  function icon(size, paths) {
    var svg = document.createElementNS(SVG, 'svg')
    var attributes = {
      'aria-hidden': 'true', width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
      stroke: 'currentColor', 'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round'
    }
    for (var name in attributes) svg.setAttribute(name, attributes[name])
    for (var i = 0; i < paths.length; i++) {
      var path = document.createElementNS(SVG, 'path')
      path.setAttribute('d', paths[i])
      svg.append(path)
    }
    return svg
  }

  function mount() {
    var host = document.createElement('acuven-chat')
    var root = host.attachShadow({ mode: 'open' })
    var sheet = new CSSStyleSheet()
    sheet.replaceSync(CSS)
    root.adoptedStyleSheets = [sheet]

    launchText = element('span', {}, [copy.launch])
    launch = element('button', { type: 'button', class: 'launch', 'aria-haspopup': 'dialog' },
      [icon('24', ['M4 5h16v11H9l-5 4z', 'M8.5 10.5h7']), launchText])
    closeButton = element('button', { type: 'button', class: 'close', 'aria-label': copy.close },
      [icon('22', ['M6 6l12 12M18 6L6 18'])])
    head = element('header', { class: 'head' }, [element('span', { class: 'who' }), closeButton])
    middle = element('div', { class: 'middle' })
    inner = element('div', { class: 'in' }, [head, middle])
    panel = element('section', { class: 'wc', role: 'dialog', 'aria-label': copy.launch }, [inner])
    panel.hidden = true

    launch.addEventListener('click', open)
    closeButton.addEventListener('click', close)
    panel.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && isOpen) {
        event.preventDefault()
        close()
      }
    })
    window.addEventListener('message', heard)
    if (wide.addEventListener) wide.addEventListener('change', layout)
    else wide.addListener(layout)
    if (window.visualViewport) {
      window.visualViewport.addEventListener('resize', layout)
      window.visualViewport.addEventListener('scroll', layout)
    }

    root.append(launch, panel)
    document.body.append(host)
  }

  function label() {
    launchText.textContent = copy.launch
    panel.setAttribute('aria-label', copy.launch)
    closeButton.setAttribute('aria-label', copy.close)
  }

  function show(state) {
    var shown = state === 'opening'
      ? element('div', { class: 'middle', role: 'status' }, [element('div', { class: 'spin' }), element('p', {}, [copy.opening])])
      : element('div', { class: 'middle', role: 'alert' }, [element('h2', {}, [copy.off]), element('p', {}, [copy.off2])])
    middle.replaceWith(shown)
    middle = shown
    head.hidden = false
    middle.hidden = false
  }

  function open() {
    if (isOpen) return
    isOpen = true
    if (!frame) {
      // The language is the one the page has at this press.
      lang = language()
      copy = COPY[lang]
      label()
      show('opening')
      makeFrame()
    } else if (ready) {
      // Before it is shown, so it can cover what it had.
      tellFrame({ type: OPENED })
    }
    launch.hidden = true
    panel.hidden = false
    layout()
    if (ready) frame.focus()
    else closeButton.focus()
  }

  function close() {
    if (!isOpen) return
    isOpen = false
    if (!ready) dropFrame()
    panel.hidden = true
    launch.hidden = false
    layout()
    launch.focus()
  }

  function makeFrame() {
    frame = element('iframe', {
      src: frameAddress + '?site_key=' + encodeURIComponent(siteKey) + '&lang=' + lang,
      title: copy.launch,
      class: 'pending',
      referrerpolicy: 'no-referrer'
    })
    ready = false
    inner.append(frame)
    timer = setTimeout(failed, WAIT_MS)
  }

  function dropFrame() {
    clearTimeout(timer)
    timer = null
    if (frame) frame.remove()
    frame = null
    ready = false
  }

  // Ten seconds without "ready": a website not allowed, a channel turned off, or no network.
  function failed() {
    dropFrame()
    show('off')
  }

  function heard(event) {
    if (!frame || event.source !== frame.contentWindow || event.origin !== origin) return
    var data = event.data
    if (!data || typeof data !== 'object') return
    if (data.type === READY && !ready) {
      ready = true
      clearTimeout(timer)
      timer = null
      frame.classList.remove('pending')
      head.hidden = true
      middle.hidden = true
      if (isOpen) frame.focus()
    } else if (data.type === CLOSE) {
      close()
    } else if (data.type === TOKEN_REQUEST && typeof data.id === 'string' && data.id && data.id.length <= 64) {
      give(data.id)
    }
  }

  // The whole screen holds the website still, and follows the visual viewport.
  function layout() {
    var whole = isOpen && !wide.matches
    if (whole) hold()
    else letGo()
    var viewport = window.visualViewport
    if (!whole || !viewport) {
      panel.style.removeProperty('--wc-top')
      panel.style.removeProperty('--wc-height')
      panel.classList.remove('keys')
      return
    }
    panel.style.setProperty('--wc-top', viewport.offsetTop + 'px')
    panel.style.setProperty('--wc-height', viewport.height + 'px')
    panel.classList.toggle('keys', window.innerHeight - viewport.height > KEYBOARD_PX)
  }

  function hold() {
    if (held) return
    var root = document.documentElement
    var body = document.body
    held = {
      x: window.pageXOffset,
      y: window.pageYOffset,
      overflow: root.style.overflow,
      position: body.style.position,
      top: body.style.top,
      left: body.style.left,
      width: body.style.width
    }
    root.style.overflow = 'hidden'
    body.style.position = 'fixed'
    body.style.top = -held.y + 'px'
    body.style.left = -held.x + 'px'
    body.style.width = '100%'
  }

  function letGo() {
    if (!held) return
    var root = document.documentElement
    var body = document.body
    var was = held
    held = null
    root.style.overflow = was.overflow
    body.style.position = was.position
    body.style.top = was.top
    body.style.left = was.left
    body.style.width = was.width
    // Straight back, even on a website that scrolls smoothly.
    var behavior = root.style.scrollBehavior
    root.style.scrollBehavior = 'auto'
    window.scrollTo(was.x, was.y)
    root.style.scrollBehavior = behavior
  }
})()

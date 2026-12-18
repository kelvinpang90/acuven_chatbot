// A connection to a browser that is already running, over its debugging address.
const CONNECT_TIMEOUT_MS = 10_000
const COMMAND_TIMEOUT_MS = 15_000

/** Rejections carry no text: the browser's own messages can hold addresses. */
export class Cdp {
  #socket
  #nextId = 1
  #waiting = new Map()
  #listeners = []

  static connect(url) {
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(url)
      const timer = setTimeout(() => {
        socket.close()
        reject(new Error(''))
      }, CONNECT_TIMEOUT_MS)
      socket.addEventListener('error', () => {
        clearTimeout(timer)
        reject(new Error(''))
      })
      socket.addEventListener('open', () => {
        clearTimeout(timer)
        resolve(new Cdp(socket))
      })
    })
  }

  constructor(socket) {
    this.#socket = socket
    socket.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data)
      if (message.id === undefined) {
        for (const listener of this.#listeners) listener(message)
      } else {
        this.#waiting.get(message.id)?.(message.error === undefined ? message.result : null)
      }
    })
    socket.addEventListener('close', () => {
      for (const settle of [...this.#waiting.values()]) settle(null)
    })
  }

  onEvent(listener) {
    this.#listeners.push(listener)
  }

  send(method, params = {}, sessionId = undefined, limitMs = COMMAND_TIMEOUT_MS) {
    return new Promise((resolve, reject) => {
      if (this.#socket.readyState !== WebSocket.OPEN) {
        reject(new Error(''))
        return
      }
      const id = this.#nextId++
      const settle = (result) => {
        clearTimeout(timer)
        this.#waiting.delete(id)
        if (result === null) reject(new Error(''))
        else resolve(result)
      }
      const timer = setTimeout(() => settle(null), limitMs)
      this.#waiting.set(id, settle)
      this.#socket.send(JSON.stringify({ id, method, params, sessionId }))
    })
  }

  close() {
    this.#socket.close()
  }
}

// Shared request-response bridge for the macOS PCMCP.app WKWebView shell.
// Modeled on window.__pcmcpPicked in files.tsx; correlates each postMessage call
// with an alphanumeric request ID and resolves from window.__pcmcpResult.

export type BridgeResult = {
  ok: boolean
  status: string
  message?: string
  path?: string
}

type BridgeHandler = { postMessage: (body: Record<string, unknown>) => void }

const pending: Record<string, (res: BridgeResult) => void> = {}
let toastHandler: ((message: string, isError?: boolean) => void) | null = null

function installGlobals() {
  if (typeof window === 'undefined') return
  const win = window as any
  win.__pcmcpResult = (id: string, raw: BridgeResult | string) => {
    const resolve = pending[id]
    if (!resolve) return
    delete pending[id]
    if (typeof raw === 'string') {
      try {
        resolve(JSON.parse(raw))
        return
      } catch {
        resolve({ ok: false, status: 'error', message: raw })
        return
      }
    }
    resolve(raw && typeof raw === 'object' ? raw : { ok: false, status: 'error', message: 'Invalid response from PCMCP app.' })
  }
  win.__pcmcpToast = (message: string, isError?: boolean) => {
    if (toastHandler && typeof message === 'string' && message) {
      toastHandler(message, Boolean(isError))
    }
  }
}

installGlobals()

function getNativeHandler(): BridgeHandler | null {
  if (typeof window === 'undefined') return null
  const h = (window as any).webkit?.messageHandlers?.pcmcp
  return h && typeof h.postMessage === 'function' ? h : null
}

export function hasNativeBridge(): boolean {
  return getNativeHandler() !== null
}

export function registerNativeToastHandler(fn: (message: string, isError?: boolean) => void): () => void {
  installGlobals()
  toastHandler = fn
  return () => {
    if (toastHandler === fn) toastHandler = null
  }
}

export function callNativeBridge(
  cmd: string,
  payload: Record<string, unknown> = {},
  timeoutMs?: number,
): Promise<BridgeResult> {
  const handler = getNativeHandler()
  if (!handler) {
    return Promise.resolve({ ok: false, status: 'unavailable', message: 'Native PCMCP app bridge is not available.' })
  }
  installGlobals()
  const id = (Math.random().toString(36).slice(2) + Date.now().toString(36)).replace(/[^a-z0-9]/gi, '')
  return new Promise((resolve) => {
    let timer: ReturnType<typeof setTimeout> | undefined
    const finish = (res: BridgeResult) => {
      if (timer !== undefined) clearTimeout(timer)
      resolve(res)
    }
    pending[id] = finish
    if (typeof timeoutMs === 'number' && timeoutMs > 0) {
      timer = setTimeout(() => {
        if (pending[id]) {
          delete pending[id]
          resolve({ ok: false, status: 'timeout', message: 'Timed out waiting for the PCMCP app.' })
        }
      }, timeoutMs)
    }
    try {
      handler.postMessage({ ...payload, cmd, id })
    } catch (e: any) {
      delete pending[id]
      finish({ ok: false, status: 'error', message: e?.message || 'Could not reach the PCMCP app.' })
    }
  })
}

import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { beforeEach, test } from 'node:test'

// A browser with one service worker, whose subscription is gone when the worker is replaced.
const store = new Map<string, string>()
const sent: string[] = []
let subscription: { endpoint: string; toJSON: () => unknown; unsubscribe: () => Promise<void> } | null = null
let permission = 'default'
let made = 0

const pushManager = {
  getSubscription: async () => subscription,
  subscribe: async () => {
    const endpoint = `device-${++made}`
    subscription = {
      endpoint,
      toJSON: () => ({ endpoint }),
      unsubscribe: async () => {
        subscription = null
      },
    }
    return subscription
  },
}
const define = (name: string, value: unknown) =>
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true })
define('window', Object.assign(globalThis, { isSecureContext: true, PushManager: class {} }))
define('navigator', { serviceWorker: { ready: Promise.resolve({ pushManager }) } })
define('localStorage', {
  getItem: (key: string) => store.get(key) ?? null,
  setItem: (key: string, value: string) => void store.set(key, value),
  removeItem: (key: string) => void store.delete(key),
})
define('Notification', {
  get permission() {
    return permission
  },
  requestPermission: async () => (permission = 'granted'),
})

// The api, of which only these calls matter here.
const API = `export const api = {
  pushKey: async () => ({ key: 'AAAA' }),
  subscribePush: async ({ endpoint }) => void globalThis.sentToServer.push(endpoint),
  unsubscribePush: async () => {},
}`
define('sentToServer', sent)
registerHooks({
  resolve: (specifier, context, next) =>
    specifier === '../api'
      ? { url: `data:text/javascript,${encodeURIComponent(API)}`, shortCircuit: true }
      : next(specifier, context),
})

const { usePush } = await import('../src/composables/usePush.ts')
const push = usePush()

beforeEach(() => {
  store.clear()
  sent.length = 0
  subscription = null
  permission = 'default'
  made = 0
})

test('a device that lost its subscription with its service worker gets a new one', async () => {
  await push.enable()
  subscription = null
  await push.restore()
  assert.equal(push.subscribed.value, true)
  assert.deepEqual(sent, ['device-1', 'device-2'])
})

test('a device that still has it hands it to the server again', async () => {
  await push.enable()
  await push.restore()
  assert.deepEqual(sent, ['device-1', 'device-1'])
})

test('a device where push was never on, or was switched off, stays without', async () => {
  await push.restore()
  await push.enable()
  await push.disable()
  sent.length = 0
  await push.restore()
  assert.equal(push.subscribed.value, false)
  assert.deepEqual(sent, [])
})

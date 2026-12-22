// Push messages from Agent-Orc (push.py): an agent finished its answer, waits for the user, hit
// its usage limit, ...
// Loaded into the generated service worker (vite.config.ts, workbox importScripts). The service
// worker cannot read the app's language setting, so it follows the browser's language.
const PUSH_TEXTS = {
  de: {
    done: '{folder} ist fertig',
    waiting: '{folder} wartet auf dich',
    test: 'Benachrichtigungen sind eingerichtet',
    handover: '{folder}: Übergabe empfohlen, Cache läuft bald ab',
    handover_done: '{folder}: Übergabe liegt vor',
    limited: '{folder}: Limit erreicht',
    unsent: '{folder}: geplanter Prompt nicht gesendet',
    reset: '{folder} verfällt bald',
    usage: 'Kontingent fast voll: {folder}',
  },
  en: {
    done: '{folder} is done',
    waiting: '{folder} is waiting for you',
    test: 'Notifications are set up',
    handover: '{folder}: handover advised, cache expires soon',
    handover_done: '{folder}: handover written',
    limited: '{folder}: usage limit reached',
    unsent: '{folder}: scheduled prompt not sent',
    reset: '{folder} lapses soon',
    usage: 'Usage limit nearly reached: {folder}',
  },
}

self.addEventListener('push', (event) => {
  const message = event.data.json()
  const texts = navigator.language.toLowerCase().startsWith('de') ? PUSH_TEXTS.de : PUSH_TEXTS.en
  const title = texts[message.kind].replace('{folder}', message.folder)
  event.waitUntil(
    self.registration.showNotification(title, {
      body: message.text,
      icon: 'pwa-192x192.png',
      // One notification per agent: a newer one replaces the older, and still alerts.
      tag: message.host ? `${message.host}/${message.session}` : message.session || message.kind,
      renotify: true,
      // `host`: the agent is another machine's (its messages are sent from here, push.py).
      data: { session: message.session, host: message.host },
    }),
  )
})

// A tap opens the agent in the workspace, in an app window that is already open if there is one.
self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const { session, host } = event.notification.data
  const page = host ? `./hosts/${encodeURIComponent(host)}/` : './'
  const target = session ? `${page}#/workspace?open=${encodeURIComponent(session)}` : page
  const url = new URL(target, self.registration.scope).href
  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      if (windows.length > 0) {
        const window = await windows[0].focus()
        return window.navigate(url)
      }
      return self.clients.openWindow(url)
    })(),
  )
})

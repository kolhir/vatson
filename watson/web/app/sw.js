'use strict';
// The part of the phone's app that stays when the app is closed: it takes a notification sent from the house and
// puts it on the phone's screen. A tap on it opens the app right where it is about: the question with its buttons,
// the answer in the conversation, the session's window. A question can be answered with the notification's own
// buttons, without opening anything. It keeps nothing and answers no requests, so the pages are always loaded fresh
// from the house.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

const ICON = { icon: '/icon-192.png?v=2', badge: '/icon-96.png?v=2', lang: 'ru' };  // Android draws the badge by its alpha only: a white shape

function show(told) {
  return self.registration.showNotification(told.title || 'Ватсон', {
    ...ICON, body: told.body || '', tag: told.tag || 'watson',
    renotify: !told.silent, silent: !!told.silent, requireInteraction: !!told.require,
    actions: Array.isArray(told.actions) ? told.actions : [],
    data: { url: told.url || '/m', ask: told.ask || null, title: told.title, body: told.body, actions: told.actions },
  });
}

self.addEventListener('push', (e) => {
  let told = {};
  try { told = e.data ? e.data.json() : {}; } catch (err) { told = { body: e.data ? e.data.text() : '' }; }
  e.waitUntil(show(told));
});

// The buttons of a question: the answer goes to the house from here, and the notification says what came of it.
const ENDED = { yes: 'Подтверждено', no: 'Отказано', timeout: 'Не дождался ответа', dropped: 'Вопрос снят' };
async function answer(data, yes) {
  const tag = 'ask-' + data.ask, text = data.body || '';
  try {
    const r = await fetch('/api/answer', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin', body: JSON.stringify({ id: data.ask, yes }) });
    const got = await r.json().catch(() => ({}));
    if (got.ok) return show({ title: yes ? 'Подтверждено' : 'Отказано', body: text, tag, url: data.url, ask: data.ask, silent: true });
    if (got.gone) return show({ title: (ENDED[got.how] || 'Вопрос уже закрыт') + ' раньше', body: text, tag, url: data.url, ask: data.ask, silent: true });
    throw new Error('refused');
  } catch (err) {  // not delivered: the question comes back with its buttons, to try again or open the app
    return show({ title: 'Ответ не дошёл до дома', body: text, tag, url: data.url, ask: data.ask, require: true, actions: data.actions });
  }
}

// Opens the app at this address: an app already open goes there itself (it is told), else a new window opens on it.
async function open(url) {
  const pages = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  const app = pages.find((p) => new URL(p.url).pathname === '/m') || pages.find((p) => 'focus' in p);
  if (app) {
    app.postMessage({ open: url });
    if (new URL(app.url).pathname !== '/m' && 'navigate' in app) return app.navigate(url).then((p) => (p || app).focus());
    return app.focus();
  }
  return self.clients.openWindow(url);
}

self.addEventListener('notificationclick', (e) => {
  const data = e.notification.data || {};
  e.notification.close();
  if ((e.action === 'yes' || e.action === 'no') && data.ask) return e.waitUntil(answer(data, e.action === 'yes'));
  e.waitUntil(open(data.url || '/m'));
});

const test = require('node:test');
const assert = require('node:assert/strict');
const app = require('../server');

test('login creates a session and logout ends it', async (context) => {
  const server = app.listen(0);
  context.after(() => server.close());
  const base = `http://127.0.0.1:${server.address().port}`;

  const initial = await fetch(`${base}/api/session`);
  assert.deepEqual(await initial.json(), { authenticated: false });

  const invalid = await fetch(`${base}/api/login`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: process.env.USERNAME, password: 'not-the-password' }) });
  assert.equal(invalid.status, 401);

  const login = await fetch(`${base}/api/login`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: process.env.USERNAME, password: process.env.PASSWORD }) });
  assert.equal(login.status, 200);
  const cookie = login.headers.get('set-cookie').split(';')[0];
  const authenticated = await fetch(`${base}/api/session`, { headers: { Cookie: cookie } });
  assert.deepEqual(await authenticated.json(), { authenticated: true });

  const logout = await fetch(`${base}/api/logout`, { method: 'POST', headers: { Cookie: cookie } });
  assert.equal(logout.status, 200);
  const ended = await fetch(`${base}/api/session`, { headers: { Cookie: cookie } });
  assert.deepEqual(await ended.json(), { authenticated: false });
});

test('storefront and local icon library are available', async (context) => {
  const server = app.listen(0);
  context.after(() => server.close());
  const base = `http://127.0.0.1:${server.address().port}`;
  assert.equal((await fetch(base)).status, 200);
  assert.equal((await fetch(`${base}/vendor/lucide/lucide.min.js`)).status, 200);
});
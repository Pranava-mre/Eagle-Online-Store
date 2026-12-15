require('dotenv').config({ override: true });

const crypto = require('node:crypto');
const path = require('node:path');
const express = require('express');
const session = require('express-session');
const helmet = require('helmet');
const { rateLimit } = require('express-rate-limit');

const app = express();
const { USERNAME, PASSWORD, SESSION_SECRET } = process.env;

if (!USERNAME || !PASSWORD || !SESSION_SECRET) {
  throw new Error('Set USERNAME, PASSWORD, and SESSION_SECRET in your .env file.');
}

app.use(helmet({ contentSecurityPolicy: false }));
app.use(express.json({ limit: '10kb' }));
app.use(session({
  secret: SESSION_SECRET,
  resave: false,
  saveUninitialized: false,
  cookie: { httpOnly: true, sameSite: 'strict', secure: process.env.NODE_ENV === 'production', maxAge: 8 * 60 * 60 * 1000 }
}));

function matches(value, expected) {
  if (typeof value !== 'string') return false;
  const actualHash = crypto.createHash('sha256').update(value).digest();
  const expectedHash = crypto.createHash('sha256').update(expected).digest();
  return crypto.timingSafeEqual(actualHash, expectedHash);
}

app.get('/api/session', (req, res) => {
  res.json({ authenticated: Boolean(req.session.authenticated) });
});

app.post('/api/login', rateLimit({ windowMs: 15 * 60 * 1000, limit: 20, standardHeaders: 'draft-7', legacyHeaders: false, message: { error: 'Too many login attempts. Please try again later.' } }), (req, res, next) => {
  if (!matches(req.body?.username, USERNAME) || !matches(req.body?.password, PASSWORD)) {
    return res.status(401).json({ error: 'Incorrect username or password.' });
  }
  req.session.regenerate((error) => {
    if (error) return next(error);
    req.session.authenticated = true;
    res.json({ authenticated: true });
  });
});

app.post('/api/logout', (req, res, next) => {
  req.session.destroy((error) => {
    if (error) return next(error);
    res.clearCookie('connect.sid');
    res.json({ authenticated: false });
  });
});

app.use('/vendor/lucide', express.static(path.join(__dirname, 'node_modules', 'lucide', 'dist', 'umd')));
app.use(express.static(path.join(__dirname, 'public')));

if (require.main === module) {
  app.listen(process.env.PORT || 3000, () => console.log(`Store available on port ${process.env.PORT || 3000}`));
}

module.exports = app;
// Local password + TOTP sign-in (#1598) over the closed #1597 interface (docs/AUTH17_LOCAL_CREDENTIALS.md).
// One place for transport, refusal wording and the QR drawing. No credential is stored here: callers
// hold secrets in component state only and clear them as soon as a step completes.
import { encodeQR } from 'qr';
import { STEP_UP_MESSAGE, announceStepUp, isStepUpRefusal } from './stepUp.js';

const API = '/api/auth17/browser/local';
const TIMEOUT_MS = 15000;
export const PENDING_CSRF = '__Host-hivemind_local_csrf';
export const SESSION_CSRF = '__Host-hivemind_csrf';

const cookieValue = name => document.cookie.split(';').map(value => value.trim())
  .find(value => value.startsWith(`${name}=`))?.slice(name.length + 1) || '';

// `csrf` names the readable cookie echoed in X-Hivemind-CSRF: the pending challenge's for `finish`,
// the browser session's for operator account changes and security operations.
export async function localCall(path, body, csrf = SESSION_CSRF) {
  let response;
  try {
    response = await fetch(`${API}/${path}`, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(TIMEOUT_MS),
      headers: { 'Content-Type': 'application/json', 'X-Hivemind-CSRF': cookieValue(csrf) }, body: JSON.stringify(body),
    });
  } catch (_) { return { ok: false, status: 0, data: {} }; }
  const data = await response.json().catch(() => ({}));
  if (isStepUpRefusal(response.status, data)) announceStepUp(path);
  return { ok: response.ok, status: response.status, data };
}

// A credential refusal is deliberately uniform on the server (no account enumeration); the wording only
// says what to check for the step the person is on.
const REFUSED = {
  signin: 'Sign-in refused. Check your email and password. After several failed attempts this account is locked for a few minutes.',
  code: 'That code was not accepted. Use the current six-digit code from your authenticator, or a recovery code. Each code works once.',
  enroll: 'This setup access was refused. It may already be used, replaced or expired (it lasts 24 hours). Ask your operator for a new one.',
  security: 'Not confirmed. Check your current password and the code from your authenticator.',
  accounts: 'Your session does not authorize this change. Sign in as a deployment operator.',
};

export function failureMessage({ status, data }, context) {
  if (isStepUpRefusal(status, data)) return STEP_UP_MESSAGE;
  if (data?.error === 'local_identifier_conflict') return 'This email already belongs to another user. Accounts are never merged by email: use “Add local sign-in” on that user instead.';
  if (status === 0) return 'Hivemind could not be reached. Check your connection and try again.';
  if (data?.error === 'local_auth_unavailable' || status === 503) return 'Local sign-in is temporarily unavailable or needs operator recovery. Try again shortly or contact your operator.';
  if (status === 404 || status === 405) return 'Local sign-in is not available on this deployment.';
  return REFUSED[context] || 'The request was refused. Check the fields and try again.';
}

// Recovery codes are 24 URL-safe characters, authenticator codes six digits; people paste either with
// stray spaces or a trailing newline.
export const cleanCode = value => String(value ?? '').replace(/\s+/g, '');

// The setup key is shown in groups of four for reading aloud; the raw seed is what gets copied.
export const groupedKey = seed => (seed.match(/.{1,4}/g) || []).join(' ');

// Dark modules as one path in module units, quiet zone included (the standard requires it); React draws it,
// so the otpauth URI never reaches innerHTML.
export function qrModules(text) {
  const rows = encodeQR(text, 'raw', { ecc: 'medium', border: 4 });
  let path = '';
  rows.forEach((row, y) => row.forEach((dark, x) => { if (dark) path += `M${x} ${y}h1v1h-1z`; }));
  return { size: rows.length, path };
}

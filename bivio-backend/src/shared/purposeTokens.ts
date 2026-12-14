import { createHash } from 'node:crypto';
import jwt from 'jsonwebtoken';
import { env } from '../config/env';
import { UnauthorizedError } from './errors';

/**
 * Verify-email, password-reset, and admin-triggered-reset tokens are all
 * short-lived, purpose-scoped JWTs signed with the refresh secret. This
 * avoids needing a dedicated token table for a v1 build — if you later want
 * revocable/one-time-use tokens, swap this for a stored-token model without
 * changing the public API shape.
 *
 * Extracted from auth.service.ts so the admin module's password-reset
 * endpoint can issue the exact same kind of token a self-service reset
 * would, rather than duplicating JWT-signing logic in a second module.
 */
export type PurposeTokenType = 'verify-email' | 'reset-password';

/**
 * Short, non-reversible fingerprint of the user's current password hash.
 * Embedding it in a token ties the token to "the password as it is now":
 * once the password changes, the fingerprint no longer matches and every
 * reset link / refresh token issued before the change stops working. This
 * gives single-use reset links and logout-everywhere-on-reset without a
 * token table or a schema migration.
 */
export function passwordFingerprint(passwordHash: string): string {
  return createHash('sha256').update(passwordHash).digest('base64url').slice(0, 16);
}

export function signPurposeToken(userId: string, purpose: PurposeTokenType, passwordHash?: string): string {
  const claims: Record<string, string> = { sub: userId, purpose };
  if (passwordHash) claims.pwv = passwordFingerprint(passwordHash);
  return jwt.sign(claims, env.JWT_REFRESH_SECRET, { expiresIn: '1h' });
}

export function verifyPurposeToken(token: string, purpose: PurposeTokenType): string {
  return verifyPurposeTokenClaims(token, purpose).sub;
}

export function verifyPurposeTokenClaims(token: string, purpose: PurposeTokenType): { sub: string; pwv?: string } {
  let payload: { sub: string; purpose: string; pwv?: string };
  try {
    payload = jwt.verify(token, env.JWT_REFRESH_SECRET) as typeof payload;
  } catch {
    throw new UnauthorizedError('This link has expired or is invalid');
  }
  if (payload.purpose !== purpose) throw new UnauthorizedError('Invalid token');
  return { sub: payload.sub, pwv: payload.pwv };
}

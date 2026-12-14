import { env } from '../config/env';

/**
 * Test-only shortcuts (mock payment sessions, the mockFail payout flag, mock
 * Google credentials) exist so local dev and the smoke/flow scripts can run
 * without real third parties. They must never be honoured in production,
 * where any client could send them. Set NODE_ENV=production when deploying.
 */
export function testHooksEnabled(): boolean {
  return env.NODE_ENV !== 'production';
}

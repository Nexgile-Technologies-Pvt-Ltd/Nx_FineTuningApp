// @vitest-environment node
import { describe, expect, it } from 'vitest';

import { isAllowedRequest, isAppPage } from './session-lock';

const development = new URL('http://localhost:5173');

describe('the network lock', () => {
  it.each(['nx-app://app/', 'nx-app://app/a.js', 'data:text/plain,x', 'blob:nx-app://app/1-2-3'])(
    'lets %s through',
    (address) => expect(isAllowedRequest(address, null)).toBe(true),
  );

  it.each([
    'https://example.com/',
    'http://127.0.0.1:8000/api/v1/core/health',
    'ws://localhost:5173/',
    'wss://example.com/',
    'file:///etc/passwd',
    'ftp://example.com/',
    'nx-app://other/',
    'nx-app://app.example.com/',
    'blob:https://example.com/1-2-3',
    'chrome://gpu/',
    'not an address',
  ])('stops %s', (address) => expect(isAllowedRequest(address, null)).toBe(false));

  it('opens only the live reload of the development server', () => {
    expect(isAllowedRequest('ws://localhost:5173/?token=1', development)).toBe(true);
    expect(isAllowedRequest('ws://localhost:9999/', development)).toBe(false);
    expect(isAllowedRequest('http://localhost:5173/', development)).toBe(false);
  });

  it('knows the pages of the app', () => {
    expect(isAppPage('nx-app://app/projects')).toBe(true);
    expect(isAppPage('nx-app://app.evil.example/')).toBe(false);
    expect(isAppPage('about:blank')).toBe(false);
  });
});

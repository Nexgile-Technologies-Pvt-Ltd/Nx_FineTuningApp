// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';

import { Bridge, isTrustedSender } from './ipc';
import { string } from './validate';

const ours = { once: () => {} };
const frame = { origin: 'nx-app://app', parent: null };

describe('who may use the bridge', () => {
  const isOurs = (contents: unknown): boolean => contents === ours;

  it('is the top frame of our own window', () => {
    expect(isTrustedSender({ sender: ours, senderFrame: frame }, isOurs)).toBe(true);
  });

  it.each([
    ['another window', { sender: {}, senderFrame: frame }],
    ['a frame inside the page', { sender: ours, senderFrame: { ...frame, parent: frame } }],
    [
      'another site',
      { sender: ours, senderFrame: { origin: 'https://evil.example', parent: null } },
    ],
    ['a page without an origin', { sender: ours, senderFrame: { origin: 'null', parent: null } }],
    ['a page that is gone', { sender: ours, senderFrame: null }],
  ])('is not %s', (_name, event) => {
    expect(isTrustedSender(event, isOurs)).toBe(false);
  });
});

describe('the bridge', () => {
  type Handler = (event: unknown, value: unknown) => Promise<unknown>;
  const setup = (): { bridge: Bridge; call: Handler; refused: ReturnType<typeof vi.fn> } => {
    const handlers = new Map<string, Handler>();
    const refused = vi.fn();
    const ipc = {
      handle: (name: string, handler: Handler) => handlers.set(name, handler),
      on: vi.fn(),
    };
    const bridge = new Bridge(ipc as never, refused);
    bridge.trust(ours as never);
    bridge.handle('test', string(5), (value) => value.toUpperCase());
    return { bridge, refused, call: (event, value) => handlers.get('test')!(event, value) };
  };

  it('answers a checked message', async () => {
    expect(await setup().call({ sender: ours, senderFrame: frame }, 'abc')).toBe('ABC');
  });

  it('refuses a stranger before it looks at the message', async () => {
    const { call, refused } = setup();
    await expect(call({ sender: {}, senderFrame: frame }, 'abc')).rejects.toThrow(
      'may not use the bridge',
    );
    expect(refused).toHaveBeenCalledWith('test', 'unknown sender');
  });

  it('refuses a message with the wrong content, and does not log the content', async () => {
    const { call, refused } = setup();
    await expect(call({ sender: ours, senderFrame: frame }, 'much too long')).rejects.toThrow();
    expect(JSON.stringify(refused.mock.calls)).not.toContain('much too long');
  });
});

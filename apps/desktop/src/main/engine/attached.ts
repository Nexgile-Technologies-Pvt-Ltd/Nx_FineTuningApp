/**
 * An engine that somebody else started, for `uv run nx dev`.
 *
 * Development only. `nx dev` passes the address and the token in the environment, which
 * other programs of the same user can read. A packaged app starts its own engine instead.
 */
import type { EngineState } from '../../preload/contract';
import type { EngineAddress, EngineLink } from './link';

export class AttachedEngine implements EngineLink {
  constructor(private readonly engine: EngineAddress) {}

  static fromEnvironment(env: NodeJS.ProcessEnv): AttachedEngine | null {
    const address = env['NX_ENGINE_URL'];
    const token = env['NX_ENGINE_TOKEN'];
    if (!address || !token) return null;
    const url = new URL(address);
    if (url.hostname !== '127.0.0.1') throw new Error('NX_ENGINE_URL has to be on 127.0.0.1.');
    return new AttachedEngine({ port: Number(url.port), token });
  }

  address(): EngineAddress {
    return this.engine;
  }

  state(): EngineState {
    return { status: 'ready', attempt: 0 };
  }

  onState(): () => void {
    return () => {};
  }

  retry(): void {}
}

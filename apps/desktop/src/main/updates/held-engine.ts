/**
 * The engine as the screens see it. After an update it looks as if it were still starting
 * until every workspace was tried, so that nobody works in one that may go back.
 */
import type { EngineState } from '../../preload/contract';
import type { EngineAddress, EngineLink } from '../engine/link';

export class HeldEngine implements EngineLink {
  private held: { step: string; done?: number; total?: number } | null = null;
  private readonly listeners = new Set<(state: EngineState) => void>();

  constructor(private readonly engine: EngineLink) {
    engine.onState(() => this.tell());
  }

  address(): EngineAddress | null {
    return this.held ? null : this.engine.address();
  }

  state(): EngineState {
    const state = this.engine.state();
    return this.held ? { status: 'starting', attempt: 0, progress: this.held } : state;
  }

  onState(listener: (state: EngineState) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  retry(): void {
    this.engine.retry();
  }

  hold(step: string, done?: number, total?: number): void {
    this.held = {
      step,
      ...(done === undefined ? {} : { done }),
      ...(total === undefined ? {} : { total }),
    };
    this.tell();
  }

  release(): void {
    if (!this.held) return;
    this.held = null;
    this.tell();
  }

  private tell(): void {
    const state = this.state();
    for (const listener of this.listeners) listener(state);
  }
}

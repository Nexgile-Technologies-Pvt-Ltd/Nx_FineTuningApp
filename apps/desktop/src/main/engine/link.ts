/** What the rest of the main process needs to know about the engine. */
import type { EngineState } from '../../preload/contract';

export interface EngineAddress {
  port: number;
  /** One-time token. Never log it, and never send it to the window. */
  token: string;
}

export interface EngineLink {
  /** Null while the engine is not ready. */
  address(): EngineAddress | null;
  state(): EngineState;
  onState(listener: (state: EngineState) => void): () => void;
  retry(): void;
}

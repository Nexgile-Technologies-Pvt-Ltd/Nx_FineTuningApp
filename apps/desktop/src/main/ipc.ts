/**
 * The main process side of the bridge.
 *
 * Each message is answered only when it comes from the top frame of one of our own
 * windows, and only after its content was checked.
 */
import type { IpcMain, IpcMainEvent, IpcMainInvokeEvent, WebContents } from 'electron';

import { APP_ORIGIN } from '../preload/contract';
import type { Check } from './validate';

type AnyEvent = IpcMainEvent | IpcMainInvokeEvent;

/** The parts of an event that the check needs, so that tests can make one. */
export interface SenderInfo {
  sender: unknown;
  senderFrame: { origin: string; parent: unknown } | null;
}

export function isTrustedSender(
  event: SenderInfo,
  isOurs: (contents: unknown) => boolean,
): boolean {
  const frame = event.senderFrame;
  // `senderFrame` is null when the frame has gone away or moved to another page.
  return (
    frame !== null && frame.parent === null && frame.origin === APP_ORIGIN && isOurs(event.sender)
  );
}

export class Bridge {
  private readonly windows = new Set<unknown>();

  constructor(
    private readonly ipc: Pick<IpcMain, 'handle' | 'on'>,
    private readonly onRefused: (channel: string, reason: string) => void,
  ) {}

  /** Only these pages get answers. */
  trust(contents: WebContents): void {
    this.windows.add(contents);
    contents.once('destroyed', () => this.windows.delete(contents));
  }

  /** Answers a question from the window. */
  handle<T, R>(
    channel: string,
    check: Check<T>,
    run: (value: T, from: WebContents) => R | Promise<R>,
  ): void {
    this.ipc.handle(channel, async (event, value: unknown) => {
      this.requireTrusted(channel, event);
      return run(this.checked(channel, check, value), event.sender);
    });
  }

  /** Takes a message that needs no answer. The window sends its parts as separate arguments. */
  on<T>(channel: string, check: Check<T>, run: (value: T, from: WebContents) => void): void {
    this.ipc.on(channel, (event, ...values: unknown[]) => {
      try {
        this.requireTrusted(channel, event);
        run(this.checked(channel, check, values), event.sender);
      } catch {
        // Already reported, and there is nobody to answer.
      }
    });
  }

  private requireTrusted(channel: string, event: AnyEvent): void {
    if (isTrustedSender(event as unknown as SenderInfo, (contents) => this.windows.has(contents)))
      return;
    this.onRefused(channel, 'unknown sender');
    throw new Error('This page may not use the bridge.');
  }

  private checked<T>(channel: string, check: Check<T>, value: unknown): T {
    try {
      return check(value, 'message');
    } catch (error) {
      this.onRefused(channel, error instanceof Error ? error.message : 'invalid message');
      throw error;
    }
  }
}

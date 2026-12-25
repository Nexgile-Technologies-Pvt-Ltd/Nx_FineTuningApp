/** What a backup asks the engine for. */
import type { Schemas } from '@nexgile/api-client';

import type { ApiRequest, ApiResponse, Problem } from '../../preload/contract';
import { BackupFailed } from './problems';

export type Workspace = Schemas['WorkspaceInfo'] & { id: string; name: string; created_at: string };
export type BackupCopy = Schemas['BackupCopyInfo'];

export interface EngineRequests {
  request(request: ApiRequest, signal?: AbortSignal): Promise<ApiResponse>;
}

const WORKSPACES = '/api/v1/core/workspaces';
const NEEDS_KEY = 'needs_recovery_key';
const BUSY = 'core.workspace_busy';

export class Engine {
  constructor(private readonly client: EngineRequests) {}

  async workspaces(): Promise<Workspace[]> {
    const all = await this.ask<Schemas['WorkspaceInfo'][]>('GET', WORKSPACES);
    // A folder that is not there has no name.
    return all.filter((one): one is Workspace => Boolean(one.id && one.name && one.created_at));
  }

  async open(): Promise<Workspace | null> {
    return (await this.workspaces()).find(({ is_open }) => is_open) ?? null;
  }

  /** Whether this version can make one. Until then, no screen says anything about backups. */
  async isReady(): Promise<boolean> {
    return (await this.ask<Schemas['BackupReady']>('GET', '/api/v1/desktop/backup-ready')).ready;
  }

  /** Copies the database, also while jobs work. The caller removes the copy. */
  copyDatabase(signal: AbortSignal): Promise<BackupCopy> {
    return this.ask('POST', '/api/v1/desktop/backup-copy', undefined, signal);
  }

  /** Opens a folder that was never on the list. Returns what the user has to wait for, or null. */
  async openFolder(folder: string, recoveryKey: string): Promise<string | null> {
    try {
      await this.ask('POST', `${WORKSPACES}/open-folder`, { folder });
    } catch (error) {
      if (!(error instanceof BackupFailed)) throw error;
      if (error.problem.code === BUSY) return error.problem.detail;
      const key = await this.key();
      if (key.is_open || key.lock !== NEEDS_KEY) throw error;
      await this.ask('POST', '/api/v1/security/workspace-key/recover', {
        recovery_key: recoveryKey,
      });
    }
    return null;
  }

  key(): Promise<Schemas['WorkspaceKeyStatus']> {
    return this.ask('GET', '/api/v1/security/workspace-key');
  }

  noteRestored(madeAt: string, app: string): Promise<unknown> {
    return this.ask('POST', '/api/v1/desktop/backup-restored', { made_at: madeAt, app });
  }

  async secretsToEnter(): Promise<{ label: string; route: string | null }[]> {
    const { secrets } = await this.ask<Schemas['SecretsView']>('GET', '/api/v1/security/secrets');
    return secrets
      .filter(({ state }) => state === 'needs_entry')
      .map(({ label, screen_path }) => ({ label, route: screen_path }));
  }

  async reopen(id: string): Promise<void> {
    await this.ask('POST', `${WORKSPACES}/${id}/open`);
  }

  async forget(folder: string): Promise<void> {
    await this.ask('POST', `${WORKSPACES}/forget-folder`, { folder });
  }

  private async ask<T>(
    method: 'GET' | 'POST',
    path: string,
    json?: unknown,
    signal?: AbortSignal,
  ): Promise<T> {
    const answer = await this.client.request(
      { method, path, ...(json === undefined ? {} : { json }) },
      signal,
    );
    const text = new TextDecoder().decode(answer.body);
    if (answer.ok) return (text === '' ? null : JSON.parse(text)) as T;
    throw new BackupFailed(JSON.parse(text) as Problem);
  }
}

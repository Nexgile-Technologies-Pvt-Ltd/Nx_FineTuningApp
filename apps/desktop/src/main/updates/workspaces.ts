/** Looks after the workspaces when another version of the app has started for the first time. */
import type { Schemas } from '@nexgile/api-client';

import type { ApiRequest, ApiResponse } from '../../preload/contract';

type Workspace = Schemas['WorkspaceInfo'];

const WORKSPACES = '/api/v1/core/workspaces';
const TOO_NEW = 'core.workspace_too_new';

/**
 * What a new version can break. Everything else, such as an unplugged disk, a locked
 * secret store or a second app, was like that before, and another version does not help.
 */
const BY_THE_VERSION = new Set([
  'core.upgrade_failed',
  'core.part_failed',
  'core.workspace_damaged',
  'core.unexpected_error',
  'engine_not_ready',
  'security.encryption_missing',
  'security.workspace_damaged',
]);

export interface WorkspaceClient {
  request(request: ApiRequest): Promise<ApiResponse>;
}

type Answer<T> = { value: T; code: null } | { value: null; code: string };

export class Workspaces {
  constructor(private readonly client: WorkspaceClient) {}

  /** Opens each workspace once, which also upgrades it. Returns the first error of the new version. */
  async tryAll(progress: (done: number, total: number) => void): Promise<string | null> {
    return this.visit(progress, async (workspace) => {
      const { code } = await this.post<Workspace>(workspace, 'open');
      return code !== null && BY_THE_VERSION.has(code) ? code : null;
    });
  }

  /** Puts back each workspace that a newer version has changed. */
  async putBack(progress: (done: number, total: number) => void): Promise<{
    restored: { name: string; copyFrom: string }[];
    failed: string[];
  }> {
    const restored: { name: string; copyFrom: string }[] = [];
    const failed: string[] = [];
    await this.visit(progress, async (workspace) => {
      if ((await this.post<Workspace>(workspace, 'open')).code !== TOO_NEW) return null;
      const name = workspace.name ?? workspace.folder;
      const copy = await this.post<Schemas['BackupInfo']>(workspace, 'restore');
      if (copy.value) restored.push({ name, copyFrom: copy.value.made_at });
      else failed.push(name);
      return null;
    });
    return { restored, failed };
  }

  /** The one that was used last comes last, so that it is open afterwards. */
  private async visit(
    progress: (done: number, total: number) => void,
    each: (workspace: Workspace) => Promise<string | null>,
  ): Promise<string | null> {
    const list = await this.ask<Workspace[]>({ path: WORKSPACES });
    if (!list.value) return list.code;
    const known = list.value.filter((workspace) => workspace.id !== null);
    known.reverse();
    for (const [at, workspace] of known.entries()) {
      progress(at, known.length);
      const stop = await each(workspace);
      if (stop !== null) return stop;
    }
    return null;
  }

  private post<T>(workspace: Workspace, action: 'open' | 'restore'): Promise<Answer<T>> {
    return this.ask({ method: 'POST', path: `${WORKSPACES}/${workspace.id}/${action}` });
  }

  private async ask<T>(request: ApiRequest): Promise<Answer<T>> {
    const answer = await this.client.request(request);
    try {
      const value = JSON.parse(new TextDecoder().decode(answer.body)) as T & { code?: string };
      if (answer.ok) return { value, code: null };
      return { value: null, code: value.code ?? 'engine_not_ready' };
    } catch {
      return { value: null, code: 'engine_not_ready' };
    }
  }
}

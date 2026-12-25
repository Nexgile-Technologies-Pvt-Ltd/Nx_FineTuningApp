/**
 * Reads what an organisation has set on this computer, from the place where only an administrator can write:
 *
 * - Windows: the registry, `HKLM\Software\Policies\Nexgile\Nx FineTuningApp`
 * - macOS: the configuration profile, `/Library/Managed Preferences/com.nexgile.nxfinetuning.plist`
 * - Linux: `/etc/nx-finetuningapp/policy.json`
 */
import { execFile } from 'node:child_process';
import { readFile } from 'node:fs/promises';

export const LINUX_FILE = '/etc/nx-finetuningapp/policy.json';

/** The bundled Python needs a moment, longer when a virus scanner sees it for the first time. */
const TIMEOUT = 15_000;
/** Far more than any policy needs. */
const MAX_SIZE = 1_000_000;

export type PolicyText =
  | { kind: 'values'; values: Record<string, unknown> }
  /** The organisation has set something, and nobody can tell what. */
  | { kind: 'unreadable'; reason: string }
  /** The reader itself did not run, so nobody can tell whether there is a policy. */
  | { kind: 'failed'; reason: string };

export interface PolicyPlace {
  platform: NodeJS.Platform;
  /** The Python inside the app, which reads the registry and property lists. */
  python: string;
  env: Record<string, string>;
  /** Read instead of the places above. Null in a packaged app. */
  file: string | null;
}

export async function readPolicy(place: PolicyPlace): Promise<PolicyText> {
  if (place.file !== null) return readPolicyFile(place.file);
  if (place.platform === 'linux') return readPolicyFile(LINUX_FILE);
  return askPython(place);
}

const nameOf = (error: unknown): string =>
  (error as NodeJS.ErrnoException).code?.toString() ??
  (error instanceof Error ? error.name : 'unknown');

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

async function readPolicyFile(file: string): Promise<PolicyText> {
  try {
    // Some editors put a mark in front, which JSON does not allow.
    const text = (await readFile(file, 'utf8')).replace(/^\uFEFF/, '');
    const values: unknown = JSON.parse(text);
    if (isRecord(values)) return { kind: 'values', values };
    return { kind: 'unreadable', reason: 'it is no JSON object' };
  } catch (error) {
    const reason = nameOf(error);
    if (reason === 'ENOENT') return { kind: 'values', values: {} };
    return { kind: 'unreadable', reason };
  }
}

/** Runs `engine/nx_engine/modules/desktop/policy.py`. */
function askPython({ python, env }: PolicyPlace): Promise<PolicyText> {
  const args = ['-I', '-B', '-X', 'utf8', '-m', 'nx_engine.modules.desktop.policy'];
  const options = { env, timeout: TIMEOUT, maxBuffer: MAX_SIZE, windowsHide: true };
  return new Promise((resolve) => {
    execFile(python, args, options, (error, text) => {
      if (error) return resolve({ kind: 'failed', reason: nameOf(error) });
      try {
        const { values, unreadable } = JSON.parse(text) as Record<string, unknown>;
        resolve(
          isRecord(values)
            ? { kind: 'values', values }
            : { kind: 'unreadable', reason: String(unreadable) },
        );
      } catch (problem) {
        resolve({ kind: 'failed', reason: nameOf(problem) });
      }
    });
  });
}

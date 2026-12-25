/** Turns a failed start into something the user can act on. */
import type { Problem } from '../../preload/contract';

export type StartProblem = Problem & { steps?: string[] };

export function spawnProblem(
  error: NodeJS.ErrnoException,
  file: string,
  platform: NodeJS.Platform,
): StartProblem {
  if (error.code === 'ENOENT') {
    return {
      status: 500,
      code: 'engine_file_missing',
      detail: `A file of the app is missing: ${file}`,
      next_step: 'Security software often removes a file that it does not know. Do this:',
      steps: [
        'Open the history or quarantine list of your security software.',
        `Restore this file and allow it: ${file}`,
        'If it is not in the list, install the app again. Your workspaces stay.',
      ],
    };
  }
  // Windows reports a file that was blocked by a virus scanner or a policy as UNKNOWN.
  if (error.code === 'EACCES' || error.code === 'EPERM' || error.code === 'UNKNOWN') {
    return {
      status: 500,
      code: 'engine_blocked',
      detail: `The computer refuses to run this file of the app: ${file}`,
      next_step: 'A security program or a rule of your company stops it. Do this:',
      steps: [
        `In your security software, allow this file: ${file}`,
        platform === 'win32'
          ? 'If your company forbids programs in your own folder, ask IT to install the app for the whole computer.'
          : 'If your company forbids programs in this folder, ask IT to install the app for the whole computer.',
        'Then choose "Try again".',
      ],
    };
  }
  return {
    status: 500,
    code: 'engine_not_started',
    detail: `The computer could not run this file of the app: ${file} (${error.code ?? error.name})`,
    next_step: 'Restart the computer and try again.',
  };
}

/** What Python says when the system refuses to load one of its libraries. */
const REFUSED_LIBRARY =
  /DLL load failed|blocked by (?:group|your|an) |failed to map segment|code signature|library load disallowed/i;

export const namesRefusedLibrary = (line: string): boolean => REFUSED_LIBRARY.test(line);

/** One of the engine's files is gone or was changed, which `files.ts` found out. */
export function damagedFileProblem(file: string, state: 'missing' | 'changed'): StartProblem {
  if (state === 'missing') {
    return spawnProblem(
      Object.assign(new Error('missing'), { code: 'ENOENT' }),
      file,
      process.platform,
    );
  }
  return {
    status: 500,
    code: 'engine_file_changed',
    detail: `A file of the app is not as it was installed: ${file}`,
    next_step: 'Install the app again. Your workspaces stay.',
  };
}

/** An update left a file of the old version behind. */
export function leftoverFileProblem(file: string): StartProblem {
  return {
    status: 500,
    code: 'engine_files_mixed',
    detail: `The app has files of two versions. This one does not belong to it: ${file}`,
    next_step: 'Remove the app and install it again. Your workspaces stay.',
  };
}

export function exitProblem(code: number | null, signal: NodeJS.Signals | null): StartProblem {
  const how = signal
    ? `was stopped by the system (${signal})`
    : `stopped with code ${code ?? 'unknown'}`;
  return {
    status: 500,
    code: 'engine_stopped',
    detail: `The engine ${how} several times in a row.`,
    next_step: 'Try again. If it happens again, create a diagnostics file and send it to support.',
  };
}

export const silentProblem: StartProblem = {
  status: 500,
  code: 'engine_silent',
  detail: 'The engine did not answer while it was starting.',
  next_step: 'Check that the disk is not full or very busy, then try again.',
};

export function mixedVersionProblem(app: string, engine: string): StartProblem {
  return {
    status: 500,
    code: 'engine_version_mismatch',
    detail: `The app is version ${app}, but its engine is version ${engine}. An update did not finish.`,
    next_step: 'Install the app again. Your workspaces stay.',
  };
}

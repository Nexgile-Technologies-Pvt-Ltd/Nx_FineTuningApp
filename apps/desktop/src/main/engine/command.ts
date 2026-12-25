/** Which program is the engine, and what it gets from the user's environment. */
import { readFileSync } from 'node:fs';
import path from 'node:path';

export interface EngineCommand {
  file: string;
  args: string[];
  cwd: string;
  env: Record<string, string>;
}

/** Written into the engine folder by `apps/desktop/build/engine.py`. */
export interface EngineBuild {
  app_version: string;
  python: string;
  /** Digest of the lockfile that the packages came from. */
  lock: string;
}

/**
 * `-I` is Python's isolated mode: it ignores every PYTHON* variable, the user's own
 * packages and the current folder. `-B` writes no files into the installed app, `-u`
 * sends messages at once, and UTF-8 is used whatever the system's language is.
 * https://docs.python.org/3.12/using/cmdline.html
 */
const PYTHON_OPTIONS = ['-I', '-B', '-u', '-X', 'utf8'];

/** Variables that would change how our Python or its libraries behave. */
const REMOVED =
  /^(PYTHON.*|VIRTUAL_ENV.*|CONDA_.*|PIP_.*|UV_.*|LD_PRELOAD|DYLD_.*|ELECTRON_.*|NODE_.*|CHROME_.*)$/i;

/** Switches for development and tests, such as made-up data or a secret store without protection. */
const FOR_DEVELOPERS = /^NX_/i;

const LOCAL_HOSTS = ['localhost', '127.0.0.1', '::1'];

export function engineEnvironment(
  env: NodeJS.ProcessEnv,
  packaged: boolean,
): Record<string, string> {
  const result: Record<string, string> = {};
  let noProxy: string[] = [];
  for (const [name, value] of Object.entries(env)) {
    if (value === undefined || REMOVED.test(name)) continue;
    if (packaged && FOR_DEVELOPERS.test(name)) continue;
    if (name.toLowerCase() === 'no_proxy') {
      noProxy = noProxy.concat(value.split(',').map((host) => host.trim()));
      continue;
    }
    result[name] = value;
  }
  // The engine talks to local model servers. That traffic must not go to a company proxy.
  const hosts = [...new Set([...noProxy, ...LOCAL_HOSTS])].filter((host) => host !== '').join(',');
  result['NO_PROXY'] = hosts;
  // Windows ignores case in names, so a second spelling would be the same variable.
  if (process.platform !== 'win32') result['no_proxy'] = hosts;
  return result;
}

export function pythonInside(engineFolder: string, platform: NodeJS.Platform): string {
  return platform === 'win32'
    ? path.join(engineFolder, 'python', 'python.exe')
    : path.join(engineFolder, 'python', 'bin', 'python3.12');
}

export interface CommandOptions {
  packaged: boolean;
  /** Electron's `process.resourcesPath`. */
  resources: string;
  dataFolder: string;
  env: NodeJS.ProcessEnv;
  platform: NodeJS.Platform;
  /** What the app itself has to tell the engine. The user cannot set these in a packaged app. */
  variables?: Record<string, string>;
}

export function engineCommand(options: CommandOptions): EngineCommand {
  const env = { ...engineEnvironment(options.env, options.packaged), ...options.variables };
  const common = { cwd: options.dataFolder, env };
  const ours = ['--mode', 'desktop', '--data-dir', options.dataFolder];

  // `nx dev` and the tests name another program here. A packaged app never looks at it.
  const replaced = options.packaged ? undefined : options.env['NX_ENGINE_COMMAND'];
  if (replaced) {
    const [file, ...args] = JSON.parse(replaced) as string[];
    if (!file) throw new Error('NX_ENGINE_COMMAND has to be a JSON list with a program.');
    return { ...common, file, args: [...args, ...ours] };
  }
  return {
    ...common,
    file: pythonInside(path.join(options.resources, 'engine'), options.platform),
    args: [...PYTHON_OPTIONS, '-m', 'nx_engine', ...ours],
  };
}

export function readEngineBuild(resources: string): EngineBuild | null {
  try {
    const file = path.join(resources, 'engine', 'build.json');
    const value = JSON.parse(readFileSync(file, 'utf8')) as Partial<EngineBuild> | null;
    const { app_version, python, lock } = value ?? {};
    if (typeof app_version !== 'string' || typeof python !== 'string') return null;
    return { app_version, python, lock: String(lock) };
  } catch {
    return null;
  }
}

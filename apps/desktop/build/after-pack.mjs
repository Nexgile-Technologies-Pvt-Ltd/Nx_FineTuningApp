/** What electron-builder calls once the folder of the app is complete, before it is signed. */
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { chmod, copyFile, open, readFile, rename, stat, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

import { FuseV1Options, FuseVersion } from '@electron/fuses';

const here = path.dirname(fileURLToPath(import.meta.url));
const run = promisify(execFile);

/** Fixed for ever: the keychain of macOS lets the engine in by this name and the team. */
const PYTHON_IDENTIFIER = 'com.nexgile.nxfinetuning.python';

/** Switches inside the program that nobody can change later: https://electronjs.org/docs/latest/tutorial/fuses */
export const FUSES = {
  version: FuseVersion.V1,
  resetAdHocDarwinSignature: true,
  [FuseV1Options.RunAsNode]: false,
  [FuseV1Options.EnableNodeOptionsEnvironmentVariable]: false,
  [FuseV1Options.EnableNodeCliInspectArguments]: false,
  [FuseV1Options.EnableEmbeddedAsarIntegrityValidation]: true,
  [FuseV1Options.OnlyLoadAppFromAsar]: true,
  [FuseV1Options.GrantFileProtocolExtraPrivileges]: false,
  // The app stores no cookies. Turned on, macOS would ask the user for its keychain.
  [FuseV1Options.EnableCookieEncryption]: false,
  [FuseV1Options.LoadBrowserProcessSpecificV8Snapshot]: false,
};

/** @param {import('electron-builder').AfterPackContext} context */
export async function finishFolder(context) {
  const { appOutDir, electronPlatformName: platform, packager } = context;
  // Here and not in the settings of electron-builder, because Linux renames the program next.
  await packager.addElectronFuses(context, FUSES);
  const engine = path.join(packager.getResourcesDir(appOutDir), 'engine');
  if (platform === 'darwin') await signEngine(engine, packager);
  if (platform === 'linux') await addStartScript(appOutDir, packager.executableName);
  // On macOS every build signs the engine, also one for a test. Apple Silicon runs nothing without a signature.
  const signed = platform === 'darwin' || (platform === 'win32' && process.env.NX_SIGN === '1');
  await refreshFileList(engine, signed);
}

/**
 * Checks that the engine arrived whole. A signature makes a file longer, so the list is
 * written again when the files were signed.
 *
 * @param {string} engine
 * @param {boolean} signed
 */
export async function refreshFileList(engine, signed) {
  const file = path.join(engine, 'files.json');
  /** @type {Record<string, [number, string]>} */
  const list = JSON.parse(await readFile(file, 'utf8'));
  for (const [name, entry] of Object.entries(list)) {
    const target = path.join(engine, ...name.split('/'));
    const { size } = await stat(target);
    if (size === entry[0]) continue;
    if (!signed) throw new Error(`${name} changed while the app was packed.`);
    entry[0] = size;
    entry[1] = createHash('sha256')
      .update(await readFile(target))
      .digest('hex');
  }
  if (signed) await writeFile(file, JSON.stringify(list));
}

/**
 * The system runs `start.sh` under the name of the app, and that runs the app.
 *
 * @param {string} folder
 * @param {string} executable
 */
async function addStartScript(folder, executable) {
  const program = path.join(folder, executable);
  await rename(program, `${program}.bin`);
  await copyFile(path.join(here, 'linux', 'start.sh'), program);
  await chmod(program, 0o755);
}

/**
 * Signs every program and library of the engine from the inside out. electron-builder
 * leaves this folder alone (`signIgnore`), and then seals it with the app.
 *
 * @param {string} engine
 * @param {import('app-builder-lib').PlatformPackager<any>} packager
 */
async function signEngine(engine, packager) {
  const signed = process.env.NX_SIGN === '1';
  const identity = signed ? process.env.NX_MAC_IDENTITY : '-';
  if (!identity) throw new Error('A signed build needs the variable NX_MAC_IDENTITY.');
  const { keychainFile } = signed ? await packager.codeSigningInfo.value : { keychainFile: null };
  const common = [
    '--force',
    '--sign',
    identity,
    ...(signed ? ['--timestamp', '--options', 'runtime'] : []),
    ...(keychainFile ? ['--keychain', keychainFile] : []),
  ];
  const list = JSON.parse(await readFile(path.join(engine, 'files.json'), 'utf8'));
  const python = 'python/bin/python3.12';
  for (const name of Object.keys(list)) {
    if (name === python || !(await isMachO(path.join(engine, name)))) continue;
    await run('codesign', [...common, path.join(engine, name)]);
  }
  await run('codesign', [
    ...common,
    '--identifier',
    PYTHON_IDENTIFIER,
    '--entitlements',
    path.join(here, 'macos', 'python.entitlements'),
    path.join(engine, python),
  ]);
}

/** @param {string} file */
async function isMachO(file) {
  const handle = await open(file);
  try {
    const { buffer, bytesRead } = await handle.read(Buffer.alloc(4), 0, 4, 0);
    // 64-bit little endian, or a file for several processors.
    return bytesRead === 4 && ['cffaedfe', 'cafebabe'].includes(buffer.toString('hex'));
  } finally {
    await handle.close();
  }
}

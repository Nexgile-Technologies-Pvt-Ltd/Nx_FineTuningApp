/** The main process: one window, one engine, and the bridge between them. */
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { app, dialog, ipcMain, Menu, nativeTheme, protocol, session, shell } from 'electron';

import { APP_SCHEME, CHANNELS, type AppCommand, type AppInfo } from '../preload/contract';
import { createAppProtocol } from './app-protocol';
import { connectBridge } from './bridge-handlers';
import { detectCapabilities, type Capabilities } from './capabilities';
import { AttachedEngine } from './engine/attached';
import { EngineClient } from './engine/client';
import { engineCommand, readEngineBuild } from './engine/command';
import { findDamagedFile, findLeftoverFile } from './engine/files';
import type { EngineLink } from './engine/link';
import { mixedVersionProblem } from './engine/problems';
import { cleanEngineLine } from './engine/stderr';
import { EngineSupervisor, StartFailure } from './engine/supervisor';
import { FileHandles } from './file-handles';
import { APP_NAME, dataFolderFromArguments, defaultDataFolder } from './folders';
import { Bridge } from './ipc';
import { createLinkHandler } from './links';
import { LogFile } from './log';
import { MainWindow, preloadPath } from './main-window';
import { buildMenu } from './menu';
import { showNotification } from './notifications';
import { lockContents, lockSession } from './session-lock';
import { SettingsFile } from './settings';

const here = path.dirname(fileURLToPath(import.meta.url));

const dataFolder =
  dataFolderFromArguments(process.argv) ??
  defaultDataFolder(process.platform, process.env, app.getPath('home'));
mkdirSync(dataFolder, { recursive: true });
app.setName(APP_NAME);
app.setPath('userData', path.join(dataFolder, 'desktop'));
app.setAppUserModelId('com.nexgile.nxfinetuning');

// Every page gets the sandbox, also one that is opened by mistake. Chromium has none when
// it runs as root, as in many containers, so a development build may start without it.
if (app.isPackaged || !app.commandLine.hasSwitch('no-sandbox')) app.enableSandbox();
protocol.registerSchemesAsPrivileged([
  {
    scheme: APP_SCHEME,
    privileges: { standard: true, secure: true, supportFetchAPI: true, codeCache: true },
  },
]);

// A second start only brings the first window to the front.
if (app.requestSingleInstanceLock()) void main();
else app.quit();

async function main(): Promise<void> {
  const log = new LogFile(path.join(dataFolder, 'logs', 'desktop.log'));
  const note = (text: string): void => log.write('app', text);
  process.on('uncaughtException', (error) => note(`Unexpected error: ${error.name}`));
  process.on('unhandledRejection', (error) =>
    note(`Unexpected error: ${error instanceof Error ? error.name : 'unknown'}`),
  );

  await app.whenReady();
  note(`Started version ${app.getVersion()} on ${process.platform} ${process.arch}.`);

  const settings = new SettingsFile(path.join(app.getPath('userData'), 'settings.json'));
  nativeTheme.themeSource = settings.get('theme');
  let capabilities: Capabilities = { notifications: false, tray: false };

  // The window: its files, its locks and its bridge.
  const developmentServer = developmentAddress();
  protocol.handle(
    APP_SCHEME,
    createAppProtocol({
      root: rendererFolder(),
      developmentServer,
      // The one of Node. Electron's own would go through the network lock of the window.
      fetch,
    }),
  );
  await lockSession(session.defaultSession, developmentServer);

  const openLink = createLinkHandler({
    confirm: async ({ url, host, warnings }) => {
      const options: Electron.MessageBoxOptions = {
        type: warnings.length > 0 ? 'warning' : 'question',
        message: `Open ${host} outside the app?`,
        detail: [url, ...warnings].join('\n\n'),
        buttons: ['Cancel', 'Open'],
        defaultId: 0,
        cancelId: 0,
      };
      const parent = mainWindow.current;
      const answer = await (parent
        ? dialog.showMessageBox(parent, options)
        : dialog.showMessageBox(options));
      return answer.response === 1;
    },
    openExternal: (url) => shell.openExternal(url),
  });
  app.on('web-contents-created', (_event, contents) => {
    lockContents(contents, { openLink: (address) => void openLink(address) });
  });

  const resources = resourcesFolder();
  const engineFolder = path.join(resources, 'engine');
  const build = readEngineBuild(resources);
  const supervisor = new EngineSupervisor({
    // After an install or an update, so that old and new files never run together.
    prepare: async (progress) => {
      const version = build ? `${build.app_version} ${build.lock}` : '';
      if (settings.get('checkedEngine') === version) return null;
      progress('Checking the files of this version');
      const problem =
        (await findDamagedFile(engineFolder)) ?? (await findLeftoverFile(engineFolder));
      if (!problem) settings.set('checkedEngine', version);
      return problem;
    },
    command: () => {
      if (build && build.app_version !== app.getVersion()) {
        throw new StartFailure(mixedVersionProblem(app.getVersion(), build.app_version));
      }
      return engineCommand({
        packaged: app.isPackaged,
        resources,
        dataFolder,
        env: process.env,
        platform: process.platform,
      });
    },
    onLog: (line) => {
      const clean = cleanEngineLine(line);
      if (clean !== null) log.write('engine', clean);
    },
    onNote: note,
    diagnose: () => findDamagedFile(engineFolder),
  });

  // `nx dev` runs the engine itself, so that a change of the screens does not restart it.
  const attached = app.isPackaged ? null : AttachedEngine.fromEnvironment(process.env);
  const engine: EngineLink = attached ?? supervisor;

  const bridge = new Bridge(ipcMain, (channel, reason) => note(`Refused ${channel}: ${reason}`));
  const mainWindow = new MainWindow({
    preload: preloadPath(here),
    stateFile: path.join(app.getPath('userData'), 'window.json'),
    engineReady: () => engine.state().status === 'ready',
    onCreated: (window) => bridge.trust(window.webContents),
    onCrash: (reason) => note(`A screen crashed (${reason}) and was loaded again.`),
  });
  const command = (value: AppCommand): void => {
    mainWindow.show().webContents.send(CHANNELS.appCommand, value);
  };

  const files = new FileHandles();
  connectBridge(bridge, {
    link: engine,
    client: new EngineClient(engine),
    files,
    chooseFiles: async (options) => {
      const window = mainWindow.current;
      if (!window) return [];
      const properties: ('openFile' | 'openDirectory' | 'multiSelections')[] = [
        options.kind === 'folder' ? 'openDirectory' : 'openFile',
      ];
      if (options.multiple) properties.push('multiSelections');
      const answer = await dialog.showOpenDialog(window, {
        properties,
        ...(options.title ? { title: options.title } : {}),
        ...(options.filters ? { filters: options.filters } : {}),
      });
      return answer.canceled ? [] : answer.filePaths;
    },
    chooseSave: async (options) => {
      const window = mainWindow.current;
      if (!window) return null;
      const answer = await dialog.showSaveDialog(window, {
        ...(options.title ? { title: options.title } : {}),
        // Only a name: the window has no say in the folder.
        ...(options.suggestedName ? { defaultPath: path.basename(options.suggestedName) } : {}),
        ...(options.filters ? { filters: options.filters } : {}),
      });
      return answer.canceled || !answer.filePath ? null : answer.filePath;
    },
    notify: async (request) => {
      if (!capabilities.notifications) return false;
      const { route } = request;
      return showNotification(request, () => {
        if (route) command({ command: 'navigate', route });
        else mainWindow.show();
      });
    },
    openLink,
    info: (): AppInfo => ({
      name: APP_NAME,
      version: app.getVersion(),
      platform: process.platform as AppInfo['platform'],
      arch: process.arch,
      packaged: app.isPackaged,
      theme: settings.get('theme'),
      capabilities,
    }),
    setTheme: (theme) => {
      settings.set('theme', theme);
      nativeTheme.themeSource = theme;
    },
  });
  engine.onState((state) => {
    mainWindow.current?.webContents.send(CHANNELS.engineStateChanged, state);
    // The screens cannot help once the app gave up, so its own page takes over.
    if (state.status === 'failed') mainWindow.reload();
  });

  app.setAboutPanelOptions({ applicationName: APP_NAME, applicationVersion: app.getVersion() });
  Menu.setApplicationMenu(
    Menu.buildFromTemplate(
      buildMenu(process.platform, APP_NAME, !app.isPackaged, {
        about: () => app.showAboutPanel(),
        openSettings: () => command({ command: 'navigate', route: '/settings' }),
        reload: () => mainWindow.reload(),
      }),
    ),
  );

  app.on('second-instance', () => mainWindow.show());
  app.on('activate', () => mainWindow.show());
  app.on('window-all-closed', () => app.quit());

  let stopped = false;
  app.on('before-quit', (event) => {
    if (stopped) return;
    event.preventDefault();
    void supervisor.stop().then(() => {
      stopped = true;
      note('Stopped.');
      app.quit();
    });
  });

  if (!attached) supervisor.start();
  mainWindow.show();
  capabilities = await detectCapabilities();
}

/** Set by the development server. A packaged app never looks at it. */
function developmentAddress(): URL | null {
  const address = process.env['ELECTRON_RENDERER_URL'];
  if (app.isPackaged || !address) return null;
  return new URL(address);
}

function rendererFolder(): string {
  const replaced = app.isPackaged ? undefined : process.env['NX_RENDERER_DIR'];
  return replaced ?? path.join(here, '..', 'renderer');
}

/** Holds the folder `engine`. The tests use one that `build/engine.py` made. */
function resourcesFolder(): string {
  const replaced = app.isPackaged ? undefined : process.env['NX_RESOURCES_DIR'];
  return replaced ?? process.resourcesPath;
}

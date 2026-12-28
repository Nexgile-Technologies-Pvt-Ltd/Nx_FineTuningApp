/** The main process: one window, one engine, and the bridge between them. */
import { mkdirSync, readFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  app,
  dialog,
  ipcMain,
  Menu,
  nativeTheme,
  powerMonitor,
  powerSaveBlocker,
  protocol,
  safeStorage,
  session,
  shell,
} from 'electron';

import {
  APP_SCHEME,
  CHANNELS,
  type AppCommand,
  type AppInfo,
  type NotificationRequest,
  type UpdateState,
} from '../preload/contract';
import { createAppProtocol } from './app-protocol';
import { Backups } from './backup/backups';
import { connectBridge } from './bridge-handlers';
import { detectCapabilities, type Capabilities } from './capabilities';
import { AttachedEngine } from './engine/attached';
import { EngineClient } from './engine/client';
import { engineCommand, engineEnvironment, pythonInside, readEngineBuild } from './engine/command';
import { findDamagedFile, findLeftoverFile } from './engine/files';
import type { EngineLink } from './engine/link';
import { mixedVersionProblem } from './engine/problems';
import { engineLineCleaner } from './engine/stderr';
import { EngineSupervisor, StartFailure } from './engine/supervisor';
import { FileHandles } from './file-handles';
import { Background } from './jobs/background';
import { readBattery } from './jobs/battery';
import { BACKGROUND, setStartAtLogin, startedAtLogin } from './jobs/login';
import { PowerGuard } from './jobs/power';
import { SmallWindow } from './jobs/small-window';
import { AppTray } from './jobs/tray';
import { isWorking, type Job } from './jobs/job';
import { JobWatcher } from './jobs/watcher';
import { LiveAlerts } from './live-alerts';
import { jobRoute, lowBattery, pluggedIn } from './jobs/words';
import { APP_NAME, dataFolderFromArguments, defaultDataFolder } from './folders';
import { Bridge } from './ipc';
import { backupPlace, Organisation } from './managed/organisation';
import { type PolicyText, readPolicy } from './managed/reader';
import { managedUpdates } from './managed/updates';
import { copyInstead, replaceOwnCopy, startInstead } from './managed/whole-computer';
import { ScreenRequests } from './servers/screens';
import { TeamServers } from './servers/servers';
import { appLinkIn, readAppLink } from './app-links';
import { computerFacts } from './diagnostics/computer';
import { Diagnostics } from './diagnostics/diagnostics';
import { DiagnosticsWindow } from './diagnostics/window';
import { createLinkHandler } from './links';
import { LogFile } from './log';
import { MainWindow, preloadPath } from './main-window';
import { buildMenu } from './menu';
import { showNotification } from './notifications';
import { lockContents, lockSession } from './session-lock';
import { SettingsFile } from './settings';
import { screenAddress } from './shell/pages';
import { HeldEngine } from './updates/held-engine';
import {
  appImageOf,
  findInstallation,
  type Installation,
  installInto,
} from './updates/installation';
import type { TrustedKeys } from './updates/release';
import { checkUpdateAddress, fetchThroughEngine } from './updates/source';
import { Updater } from './updates/updater';
import { Workspaces } from './updates/workspaces';

const here = path.dirname(fileURLToPath(import.meta.url));
const QUIT = '--quit';
/** Milliseconds after a key or the mouse. What the screens ask for later, they ask by themselves. */
const IN_USE_FOR = 60_000;

const dataFolder =
  dataFolderFromArguments(process.argv) ??
  defaultDataFolder(process.platform, process.env, app.getPath('home'));
mkdirSync(dataFolder, { recursive: true });
app.setName(APP_NAME);
app.setPath('userData', path.join(dataFolder, 'desktop'));
app.setAppUserModelId('com.nexgile.nxfinetuning');

// The AppImage starts the app with this switch when the system forbids a sandbox.
// Read here, because `enableSandbox` takes the switch away.
const withoutSandbox = app.commandLine.hasSwitch('no-sandbox');
// Every page gets the sandbox, also one that is opened by mistake. Chromium has none when
// it runs as root, as in many containers, so a development build may start without it.
if (app.isPackaged || !withoutSandbox) app.enableSandbox();
protocol.registerSchemesAsPrivileged([
  {
    scheme: APP_SCHEME,
    privileges: { standard: true, secure: true, supportFetchAPI: true, codeCache: true },
  },
]);

// A second start only brings the first window to the front. With `--quit`, which the
// installer uses, it asks the first one to stop.
const onlyQuit = process.argv.includes(QUIT);
// macOS sends a link as an event, and the first one before the app is ready.
let openAppLink = (address: string): void => void linksBefore.push(address);
const linksBefore: string[] = [];
app.on('open-url', (event, address) => {
  event.preventDefault();
  openAppLink(address);
});
const thisCopy = { platform: process.platform, env: process.env, program: process.execPath };
const instead = app.isPackaged && !onlyQuit ? copyInstead(thisCopy, app.getVersion()) : null;
if (instead) {
  // The organisation has installed the app for all users, so that copy is the one that counts.
  const link = appLinkIn(process.argv);
  const forIt = process.argv.slice(1).filter(isForTheNextStart);
  startInstead(instead, link ? [...forIt, link] : forIt, thisCopy);
  app.quit();
} else if (app.requestSingleInstanceLock() && !onlyQuit) void main();
else app.quit();

/** Our own switches, and none that is only for the browser inside. */
function isForTheNextStart(argument: string): boolean {
  return argument.startsWith('--data-dir=') || argument === BACKGROUND;
}

async function main(): Promise<void> {
  const log = new LogFile(path.join(dataFolder, 'logs', 'desktop.log'));
  const note = (text: string): void => log.write('app', text);
  process.on('uncaughtException', (error) => note(`Unexpected error: ${error.name}`));
  process.on('unhandledRejection', (error) =>
    note(`Unexpected error: ${error instanceof Error ? error.name : 'unknown'}`),
  );

  // Read while the rest of the app gets ready.
  const policy = readOrganisation();
  await app.whenReady();
  if (app.isPackaged && withoutSandbox) return refuseWithoutSandbox(note);
  note(`Started version ${app.getVersion()} on ${process.platform} ${process.arch}.`);

  const settings = new SettingsFile(path.join(app.getPath('userData'), 'settings.json'));
  nativeTheme.themeSource = settings.get('theme');
  let capabilities: Capabilities = { notifications: false, tray: false };
  if (app.isPackaged) void takeOver(settings, note);
  const { testBuild, updateKeys, updateAddress } = readBuild();
  const resources = resourcesFolder();
  const build = readEngineBuild(resources);
  const organisation = await Organisation.begin(
    {
      platform: process.platform,
      read: readOrganisation,
      wasSet: {
        get: () => settings.get('managed'),
        set: (value) => settings.set('managed', value),
      },
      changed: (state) => {
        mainWindow.current?.webContents.send(CHANNELS.organisationStateChanged, state);
      },
      isReplaced: () => {
        const now = readEngineBuild(resources);
        return build !== null && now !== null && now.app_version !== build.app_version;
      },
      every: app.isPackaged ? undefined : Number(process.env['NX_POLICY_EVERY']) || undefined,
      note,
    },
    policy,
  );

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

  const engineFolder = path.join(resources, 'engine');
  const cleanEngineLine = engineLineCleaner();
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
        variables: organisation.engineVariables(),
      });
    },
    onLog: (line) => {
      const clean = cleanEngineLine(line);
      if (clean !== null) log.write('engine', clean);
    },
    onNote: note,
    // Who lets the app start at login wants the jobs to go on after a restart without a question.
    interruptedJobs: () => (settings.get('startAtLogin') ? 'go_on' : 'ask'),
    diagnose: () => findDamagedFile(engineFolder),
  });

  // `nx dev` runs the engine itself, so that a change of the screens does not restart it.
  const attached = app.isPackaged ? null : AttachedEngine.fromEnvironment(process.env);
  const realEngine: EngineLink = attached ?? supervisor;
  const engine = new HeldEngine(realEngine);

  /** The jobs were asked, and the app is on its way out. */
  let leaving = false;
  let stopped = false;

  const bridge = new Bridge(ipcMain, (channel, reason) => note(`Refused ${channel}: ${reason}`));
  const mainWindow = new MainWindow({
    preload: preloadPath(here),
    stateFile: path.join(app.getPath('userData'), 'window.json'),
    titleSuffix: () => {
      const server = servers.currentName;
      const place = server === null ? '' : ` - Team server ${server}`;
      return place + (testBuild ? ' (unsigned test build)' : '');
    },
    engineReady: () => engine.state().status === 'ready',
    onCreated: (window) => {
      bridge.trust(window.webContents);
      endWithSession(window);
      window.webContents.on('input-event', () => {
        lastInput = Date.now();
        servers.noteInput();
      });
      window.webContents.on('did-start-navigation', (event) => {
        if (event.isMainFrame && !event.isSameDocument) servers.windowStarts();
      });
      background.windowOpened();
    },
    onClosed: () => {
      if (stopped || leaving) return;
      void background.windowClosed().then((stays) => {
        if (stays) void alerts.look();
        else app.quit();
      });
    },
    onCrash: (reason) => note(`A screen crashed (${reason}) and was loaded again.`),
  });
  const command = (value: AppCommand): void => {
    const open = mainWindow.current !== null;
    const window = mainWindow.show(screenAddress(value.route));
    // A new window opens on the screen by itself.
    if (open) window.webContents.send(CHANNELS.appCommand, value);
  };
  /** Opens a screen on a team server, or on this computer with null, wherever the window is now. */
  const openAt = async (server: string | null, route: string): Promise<void> => {
    if (server === servers.current) return command({ command: 'navigate', route });
    const window = mainWindow.current;
    if (window) {
      mainWindow.show();
      const answer = await dialog.showMessageBox(window, {
        type: 'question',
        message: `This belongs to ${servers.nameOf(server)}. Go there now?`,
        detail: `You are on ${servers.nameOf(servers.current)}. What you have not saved there is lost.`,
        buttons: ['Stay here', 'Go there'],
        defaultId: 0,
        cancelId: 0,
        noLink: true,
      });
      if (answer.response !== 1) return;
    }
    servers.use(server, route);
    if (!window) mainWindow.show(screenAddress(route));
  };
  /** Someone clicked a link in a message. It is text from outside, and only ever opens a screen. */
  const openFromOutside = async (address: string): Promise<void> => {
    const link = readAppLink(address);
    if (!link) {
      note('A link to the app was not understood.');
      return void mainWindow.show();
    }
    const { route, server } = link;
    if (server === null) {
      if (engine.state().status === 'ready') return command({ command: 'navigate', route });
      // The start screen goes on to this one.
      mainWindow.show();
      return mainWindow.open(screenAddress(route));
    }
    mainWindow.show();
    // The engine has the list of the servers.
    if (!(await ready)) return;
    await servers.refresh();
    const id = servers.idAt(server);
    if (id !== undefined) return openAt(id, route);
    const window = mainWindow.show();
    await dialog.showMessageBox(window, {
      type: 'info',
      message: `You have not added the team server ${new URL(server).host} to this app.`,
      detail:
        'The link that you opened leads there. If you know this server, add it in the settings under ' +
        '“Team servers”, and open the link again.',
      buttons: ['Close'],
      noLink: true,
    });
  };
  /** `server` says where the screen of the notification is. Left out, it is the same everywhere. */
  const notify = async (request: NotificationRequest, server?: string | null): Promise<boolean> => {
    if (!capabilities.notifications) return false;
    const { route } = request;
    return showNotification(request, () => {
      if (!route) mainWindow.show();
      else if (server === undefined) command({ command: 'navigate', route });
      else void openAt(server, route);
    });
  };

  // Work without a window
  const client = new EngineClient(engine);
  let lastInput = 0;
  const servers = new TeamServers({
    client,
    chosen: {
      get: () => settings.get('teamServer') || null,
      set: (id) => settings.set('teamServer', id ?? ''),
    },
    openExternal: (url) => shell.openExternal(url),
    changed: (state) => {
      mainWindow.current?.webContents.send(CHANNELS.serversStateChanged, state);
    },
    startAgain: (route) => mainWindow.startAgain(screenAddress(route)),
    toFront: () => {
      if (mainWindow.current) mainWindow.show();
    },
  });
  const screens = new ScreenRequests(client, servers, () => Date.now() - lastInput < IN_USE_FOR);
  const jobs = new JobWatcher(engine, client);
  const alerts = new LiveAlerts(engine, client, {
    // The screens of a team server know nothing about the models of this computer.
    hasWindow: () => mainWindow.current !== null && servers.current === null,
    notify: (request) => notify(request, null),
  });
  const openJob = (job: Job): void => void openAt(null, jobRoute(job));
  const tray = new AppTray({ open: () => mainWindow.show(), openJob, quit: () => app.quit() });
  const smallWindow = new SmallWindow({
    preload: preloadPath(here),
    onCreated: (window) => {
      bridge.trust(window.webContents);
      endWithSession(window);
    },
    onOpen: (route) => void openAt(null, route),
    onQuit: () => app.quit(),
  });
  const background = new Background({
    jobs,
    settings,
    hasTray: () => capabilities.tray,
    showBehind: (active) => {
      if (active === null) {
        tray.hide();
        smallWindow.close();
        return;
      }
      if (capabilities.tray) tray.show(active);
      smallWindow.open(!capabilities.tray);
    },
    hasWindow: () => mainWindow.current !== null,
    isWatched: () => mainWindow.current?.isFocused() ?? false,
    closeWindow: () => mainWindow.current?.close(),
    ask: async (question) => {
      const options: Electron.MessageBoxOptions = {
        type: 'question',
        ...question,
        defaultId: 0,
        cancelId: 0,
        noLink: true,
      };
      const parent = mainWindow.current;
      const answer = await (parent
        ? dialog.showMessageBox(parent, options)
        : dialog.showMessageBox(options));
      return answer.response;
    },
    showWaiting: () => mainWindow.showClosing(),
    notify: (title, body, job) =>
      void notify({ title, body, ...(job ? { route: jobRoute(job) } : {}) }, null),
  });
  const power = new PowerGuard({
    keepAwake: () => settings.get('keepAwake'),
    supply: async () => {
      const page = mainWindow.current ?? smallWindow.current;
      const battery = await readBattery(page?.webContents ?? null);
      // Electron cannot tell on Linux, and there the page can.
      const onBattery =
        process.platform === 'linux'
          ? battery?.charging === false
          : powerMonitor.isOnBatteryPower();
      return { onBattery, level: battery?.level ?? null };
    },
    stayAwake: () => {
      const blocker = powerSaveBlocker.start('prevent-app-suspension');
      return () => powerSaveBlocker.stop(blocker);
    },
    jobs: () => jobs.active(),
    act: (id, action) => jobs.act(id, action),
    onLow: (paused) => {
      note(`The battery is low, so ${paused.length} job(s) were paused.`);
      void notify(lowBattery(paused));
    },
    onPluggedIn: (resumed) => void notify(pluggedIn(resumed)),
  });
  jobs.listen({
    onActive: (active) => {
      background.jobsChanged(active);
      void power.look();
    },
    onNews: (job) => background.jobNews(job),
  });
  powerMonitor.on('on-battery', () => void power.look());
  powerMonitor.on('on-ac', () => void power.look());
  powerMonitor.on('resume', () => {
    note('The computer woke up.');
    void jobs.look();
    void power.look();
  });

  // Other versions of the app
  let quitForUpdate = false;
  const appImage = appImageOf({ env: process.env, program: process.execPath });
  const pretended = app.isPackaged ? undefined : process.env['NX_UPDATE_INTO'];
  const installation = pretended
    ? installInto(pretended)
    : findInstallation({
        platform: process.platform,
        env: process.env,
        program: process.execPath,
        args: process.argv.slice(1).filter((argument) => argument.startsWith('--data-dir=')),
        releaseLock: () => app.releaseSingleInstanceLock(),
      });
  const updater = new Updater({
    version: app.getVersion(),
    folder: path.join(dataFolder, 'updates'),
    keys: updateKeys,
    installation,
    blocked:
      organisation.values.UpdateMode === 'off'
        ? 'organisation'
        : whyNoUpdate(installation, updateKeys, testBuild, Boolean(pretended)),
    settings: managedUpdates(
      organisation.values,
      { get: () => settings.get('updates'), set: (value) => settings.set('updates', value) },
      { mode: 'ask', address: updateAddress, delayDays: 0, stayOn: '' },
    ),
    fetch: (...file) => fetchThroughEngine(client, ...file),
    mayQuit: (newVersion) => background.mayQuit(newVersion),
    quit: () => {
      quitForUpdate = true;
      mainWindow.showInstalling();
      app.quit();
    },
    startAgain: () => app.relaunch(appImage ? { execPath: appImage } : {}),
    changed: (state) => {
      mainWindow.current?.webContents.send(CHANNELS.updatesStateChanged, state);
    },
    notify: (title, body) => void notify({ title, body, route: '/settings' }),
    note,
  });

  const { BackupFolder: backupFolder } = organisation.values;
  const backups = new Backups({
    client,
    version: app.getVersion(),
    dataFolder,
    notes: { get: () => settings.get('backups'), set: (value) => settings.set('backups', value) },
    safe: {
      // Without a password store, Electron on Linux hides a text behind a password that everybody knows.
      works: () =>
        safeStorage.isEncryptionAvailable() &&
        (process.platform !== 'linux' || safeStorage.getSelectedStorageBackend() !== 'basic_text'),
      lock: (text) => safeStorage.encryptString(text).toString('base64'),
      unlock: (locked) => safeStorage.decryptString(Buffer.from(locked, 'base64')),
    },
    place: backupFolder === undefined ? undefined : backupPlace(backupFolder),
    changed: (state) => {
      mainWindow.current?.webContents.send(CHANNELS.backupsStateChanged, state);
    },
    notify: (title, body) => void notify({ title, body, route: '/settings' }),
    note,
  });

  // The file for support
  const diagnosticsWindow = new DiagnosticsWindow({
    preload: preloadPath(here),
    onCreated: (window) => {
      bridge.trust(window.webContents);
      endWithSession(window);
    },
    onClosed: () => diagnostics.forget(),
  });
  const diagnostics = new Diagnostics({
    client,
    logFile: log.file,
    privateWords: () => ({
      user: os.userInfo().username,
      home: app.getPath('home'),
      computer: os.hostname(),
    }),
    app: () => {
      const { status, attempt } = engine.state();
      return {
        version: app.getVersion(),
        packaged: app.isPackaged,
        test_build: testBuild,
        engine_build: build ? { version: build.app_version, python: build.python } : null,
        engine_status: status,
        engine_attempt: attempt,
        running_seconds: Math.round(process.uptime()),
        electron: process.versions.electron,
        chromium: process.versions.chrome,
        node: process.versions.node,
        ...capabilities,
      };
    },
    computer: () => computerFacts(dataFolder),
    settings: () => {
      const { mode, address, delayDays, stayOn } = updater.state().settings;
      return {
        theme: settings.get('theme'),
        keep_awake: settings.get('keepAwake'),
        start_at_login: settings.get('startAtLogin'),
        works_on_team_server: servers.current !== null,
        set_by_organisation: organisation.state().settings.map(({ name, isValid }) => ({
          name,
          valid: isValid,
        })),
        updates: {
          mode,
          address: address === '' ? 'none' : address === updateAddress ? 'usual' : 'own address',
          delay_days: delayDays,
          stay_on: stayOn,
        },
        backups: Object.values(settings.get('backups')).map(({ last, schedule }) => ({
          last_at: last?.at ?? null,
          every: schedule?.every ?? null,
          with_models: schedule?.withModels ?? null,
        })),
      };
    },
    problems: async () => ({
      engine: engine.state().problem?.code ?? null,
      update: updater.state().problem?.code ?? null,
      backup: (await backups.state()).problem?.code ?? null,
    }),
    choosePlace: async (suggestedName) => {
      const window = diagnosticsWindow.current;
      if (!window) return null;
      const answer = await dialog.showSaveDialog(window, {
        title: 'Save the diagnostics file',
        defaultPath: suggestedName,
        filters: [{ name: 'ZIP', extensions: ['zip'] }],
      });
      return answer.canceled || !answer.filePath ? null : answer.filePath;
    },
    note,
  });

  const files = new FileHandles();
  connectBridge(bridge, {
    link: engine,
    screens,
    servers,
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
    notify: (request) => notify(request, servers.current),
    openLink,
    info: (): AppInfo => ({
      name: APP_NAME,
      version: app.getVersion(),
      platform: process.platform as AppInfo['platform'],
      arch: process.arch,
      packaged: app.isPackaged,
      testBuild,
      theme: settings.get('theme'),
      capabilities,
    }),
    setTheme: (theme) => {
      settings.set('theme', theme);
      nativeTheme.themeSource = theme;
    },
    background: {
      settings: () => ({
        keepAwake: settings.get('keepAwake'),
        startAtLogin: app.isPackaged ? settings.get('startAtLogin') : null,
      }),
      change: ({ keepAwake, startAtLogin }) => {
        if (keepAwake) settings.set('keepAwake', keepAwake);
        if (typeof startAtLogin === 'boolean' && app.isPackaged) {
          setStartAtLogin(startAtLogin);
          settings.set('startAtLogin', startAtLogin);
        }
        void power.look();
      },
      away: () => settings.get('awaySince') || null,
      seen: () => background.seen(),
      jobs: () => jobs.active(),
      endedRuns: () => background.endedRuns,
    },
    updates: updater,
    backups,
    organisation,
    diagnostics: {
      open: () => diagnosticsWindow.open(),
      collect: () => diagnostics.collect(),
      lines: (section, from) => diagnostics.lines(section, from),
      save: (sections) => diagnostics.save(sections),
    },
  });
  engine.onState((state) => {
    mainWindow.current?.webContents.send(CHANNELS.engineStateChanged, state);
    // The screens cannot help once the app gave up, so its own page takes over.
    if (state.status === 'failed') mainWindow.reload();
  });

  app.setAboutPanelOptions({
    applicationName: APP_NAME,
    applicationVersion: app.getVersion() + (testBuild ? ' (unsigned test build)' : ''),
  });
  Menu.setApplicationMenu(
    Menu.buildFromTemplate(
      buildMenu(process.platform, APP_NAME, !app.isPackaged, {
        about: () => app.showAboutPanel(),
        openSettings: () => command({ command: 'navigate', route: '/settings' }),
        reload: () => mainWindow.reload(),
        step: (by) => mainWindow.step(by),
        diagnostics: () => diagnosticsWindow.open(),
      }),
    ),
  );

  app.on('second-instance', (_event, args) => {
    const link = appLinkIn(args);
    if (args.includes(QUIT)) app.quit();
    else if (link) openAppLink(link);
    else if (!startedAtLogin(args)) mainWindow.show();
  });
  app.on('activate', () => mainWindow.show());
  // The main window decides in `onClosed`. Without this listener, Electron would quit.
  app.on('window-all-closed', () => {});

  const stopAndQuit = async (mayInstall: boolean): Promise<void> => {
    organisation.close();
    updater.close();
    power.close();
    jobs.close();
    alerts.close();
    tray.hide();
    smallWindow.close();
    diagnosticsWindow.close();
    await backups.close();
    await supervisor.stop();
    stopped = true;
    note('Stopped.');
    if (mayInstall) await updater.exit();
    app.quit();
  };
  app.on('before-quit', async (event) => {
    if (stopped) return;
    event.preventDefault();
    if (leaving || !(quitForUpdate || (await background.mayQuit())) || leaving) return;
    leaving = true;
    await stopAndQuit(true);
  });
  /** The user logs out, or the computer shuts down. */
  const endNow = async (): Promise<void> => {
    if (leaving) return;
    leaving = true;
    note('The session ends.');
    await background.endNow();
    // The computer would stop an installer in the middle.
    await stopAndQuit(false);
  };
  const endWithSession = (window: Electron.BrowserWindow): void => {
    window.on('session-end', () => void endNow());
  };
  powerMonitor.on('shutdown', (event?: Electron.Event) => {
    event?.preventDefault();
    void endNow();
  });
  for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP'] as const) {
    process.on(signal, () => void endNow());
  }

  const ready = new Promise<boolean>((resolve) => {
    engine.onState(({ status }) => {
      if (status === 'ready') resolve(true);
      if (status === 'failed') resolve(false);
    });
  });
  const wentOn = ready.then((works) => (works ? background.goOn() : undefined));
  await updater.begin();
  void lookAfterWorkspaces(engine, realEngine, updater);
  organisation.start();
  updater.start();
  backups.start();
  jobs.start();
  alerts.start();
  power.start();
  if (!attached) supervisor.start();
  const withoutWindow = startedAtLogin(process.argv);
  const link = appLinkIn(process.argv) ?? linksBefore.at(-1);
  openAppLink = (address) => void openFromOutside(address);
  if (link) openAppLink(link);
  else if (!withoutWindow) mainWindow.show();
  capabilities = await detectCapabilities();
  if (!withoutWindow) return;
  // At login. Without work there is no reason to stay.
  await wentOn;
  await jobs.look();
  if (mainWindow.current || leaving) return;
  if (jobs.active().some(isWorking)) background.startBehind();
  else app.quit();
}

/** This copy may be the one for all users, and the user had one before. */
async function takeOver(settings: SettingsFile, note: (text: string) => void): Promise<void> {
  const here = { ...thisCopy, home: app.getPath('home'), version: app.getVersion() };
  const done = await replaceOwnCopy(here, (folder) => shell.trashItem(folder));
  if (done === null) return;
  const said = {
    removed: 'This copy is for all users, so the one that this user had installed is removed.',
    newer: 'This user has a newer version of the app, which stays until this one is as new.',
    failed: 'The copy that this user had installed could not be removed.',
  };
  note(said[done]);
  // It named the program that is gone now.
  if (done === 'removed' && settings.get('startAtLogin')) setStartAtLogin(true);
}

function whyNoUpdate(
  installation: Installation,
  keys: TrustedKeys,
  testBuild: boolean,
  pretended: boolean,
): UpdateState['blocked'] {
  if (!app.isPackaged && !pretended) return 'development';
  if (Object.keys(keys).length === 0) return 'no_keys';
  // macOS replaces an app only when both versions carry the same certificate.
  if (process.platform === 'darwin' && testBuild) return 'unsigned';
  return installation.mayReplace() ? null : 'administrator';
}

/**
 * The first start of another version. The window waits until each workspace was opened, or
 * put back, because the app may still return to the version before.
 */
async function lookAfterWorkspaces(
  engine: HeldEngine,
  realEngine: EngineLink,
  updater: Updater,
): Promise<void> {
  if (!updater.toCheck && !updater.cameBackFrom) return;
  const text = updater.toCheck
    ? 'Checking your workspaces with the new version'
    : 'Putting your workspaces back to how they were before the update';
  const progress = (done: number, total: number): void => engine.hold(text, done, total);
  engine.hold(text);
  const works = await new Promise<boolean>((resolve) => {
    const look = (): void => {
      const { status } = realEngine.state();
      if (status === 'ready') resolve(true);
      if (status === 'failed') resolve(false);
    };
    realEngine.onState(look);
    look();
  });
  const workspaces = new Workspaces(new EngineClient(realEngine));
  if (updater.toCheck) {
    const broken = works
      ? await workspaces.tryAll(progress)
      : (realEngine.state().problem?.code ?? 'engine_not_started');
    // Whoever closes the app during the check says nothing about the version. The next start checks again.
    if (['stopping', 'stopped'].includes(realEngine.state().status)) return;
    if (broken !== null && (await updater.returnByItself(broken))) return;
    updater.accept();
  } else if (works) {
    const { restored, failed } = await workspaces.putBack(progress);
    updater.settled(restored, failed);
  }
  engine.release();
}

/**
 * The window shows text from documents that anybody may have written. Without Chromium's
 * sandbox a mistake in the browser would give such a document the rights of the user.
 */
function refuseWithoutSandbox(note: (text: string) => void): void {
  note('Not started, because the system does not allow a sandbox.');
  dialog.showErrorBox(
    `${APP_NAME} cannot protect you on this computer`,
    'The system does not let the app lock its window away from your files, so it does not start.\n\n' +
      'Install the DEB or RPM package of the app, which sets this up. ' +
      'Or ask IT to allow user namespaces for this app.',
  );
  app.exit(1);
}

interface Build {
  testBuild: boolean;
  /** Who may sign an update. Empty until the company has made its keys. */
  updateKeys: TrustedKeys;
  /** Where updates come from until the user or the company says otherwise. */
  updateAddress: string;
}

/** `build/electron-builder.mjs` writes this into the packed `package.json`. */
function readBuild(): Build {
  if (!app.isPackaged) {
    const keys = JSON.parse(process.env['NX_UPDATE_KEYS'] ?? '{}') as TrustedKeys;
    return { testBuild: false, updateKeys: keys, updateAddress: '' };
  }
  const file = path.join(app.getAppPath(), 'package.json');
  const written = JSON.parse(readFileSync(file, 'utf8')) as Partial<Build>;
  return {
    testBuild: written.testBuild !== false,
    updateKeys: written.updateKeys ?? {},
    updateAddress: checkUpdateAddress(written.updateAddress ?? '') ?? '',
  };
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

/** A development build reads only the file that a test names, whatever is set on the computer. */
async function readOrganisation(): Promise<PolicyText> {
  const file = process.env['NX_POLICY_FILE'] ?? null;
  if (!app.isPackaged && file === null) return { kind: 'values', values: {} };
  return readPolicy({
    platform: process.platform,
    python: pythonInside(path.join(resourcesFolder(), 'engine'), process.platform),
    env: engineEnvironment(process.env, app.isPackaged),
    file: app.isPackaged ? null : file,
  });
}

/** Holds the folder `engine`. The tests use one that `build/engine.py` made. */
function resourcesFolder(): string {
  const replaced = app.isPackaged ? undefined : process.env['NX_RESOURCES_DIR'];
  return replaced ?? process.resourcesPath;
}

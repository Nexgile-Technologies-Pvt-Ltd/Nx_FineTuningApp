/**
 * Runs in the sandboxed window before any screen, and hands the screens `window.nx`.
 *
 * Keep it small. It passes messages on and checks nothing: the main process checks
 * the sender and the content of each one. `ipcRenderer` itself never reaches a screen.
 */
import { contextBridge, ipcRenderer, webUtils } from 'electron';

import {
  CHANNELS,
  type AppCommand,
  type BackupState,
  type EngineEvent,
  type EngineState,
  type UpdateState,
  type EventBatch,
  type EventStreamState,
  type NxBridge,
  type OrganisationState,
  type ServersState,
} from './contract';
import { REQUEST_CHANNEL } from '../shared/bridge';

function listen<T>(channel: string, listener: (value: T) => void): () => void {
  // The event object holds `sender`, so it must not reach the screen.
  const wrapped = (_event: unknown, value: T): void => listener(value);
  ipcRenderer.on(channel, wrapped);
  return () => {
    ipcRenderer.removeListener(channel, wrapped);
  };
}

interface Subscriber {
  onEvent: (event: EngineEvent) => void;
  onState: ((state: EventStreamState) => void) | undefined;
}

const subscribers = new Map<string, Subscriber>();
let nextSubscription = 0;

ipcRenderer.on(CHANNELS.eventsMessage, (_event, batch: EventBatch) => {
  const subscriber = subscribers.get(batch.subscription);
  if (!subscriber) return;
  if (batch.state) subscriber.onState?.(batch.state);
  for (const event of batch.events ?? []) subscriber.onEvent(event);
});

const bridge: NxBridge = {
  request: (request) => ipcRenderer.invoke(REQUEST_CHANNEL, request),
  api: {
    request: (request) => ipcRenderer.invoke(CHANNELS.apiRequest, request),
    cancel: (id) => ipcRenderer.send(CHANNELS.apiCancel, id),
    upload: (request) => ipcRenderer.invoke(CHANNELS.apiUpload, request),
    download: (request) => ipcRenderer.invoke(CHANNELS.apiDownload, request),
  },
  events: {
    subscribe: (filter, onEvent, onState) => {
      nextSubscription += 1;
      const id = String(nextSubscription);
      subscribers.set(id, { onEvent, onState });
      ipcRenderer.send(CHANNELS.eventsSubscribe, id, filter);
      return () => {
        if (subscribers.delete(id)) ipcRenderer.send(CHANNELS.eventsUnsubscribe, id);
      };
    },
  },
  files: {
    choose: (options) => ipcRenderer.invoke(CHANNELS.filesChoose, options),
    chooseSave: (options) => ipcRenderer.invoke(CHANNELS.filesChooseSave, options),
    fromDrop: (files) =>
      ipcRenderer.invoke(
        CHANNELS.filesDropped,
        // A `File` that a script made up has no path, so it gives an empty string.
        files.map((file) => webUtils.getPathForFile(file)).filter((path) => path !== ''),
      ),
    release: (ids) => ipcRenderer.invoke(CHANNELS.filesRelease, ids),
    write: async (id, content) => {
      const problem = await ipcRenderer.invoke(CHANNELS.filesWrite, { to: id, content });
      if (problem !== null) throw new Error(problem);
    },
  },
  notifications: {
    show: (request) => ipcRenderer.invoke(CHANNELS.notificationsShow, request),
  },
  app: {
    info: () => ipcRenderer.invoke(CHANNELS.appInfo),
    openLink: (url) => ipcRenderer.invoke(CHANNELS.appOpenLink, url),
    setTheme: (theme) => ipcRenderer.invoke(CHANNELS.appSetTheme, theme),
    onCommand: (listener) => listen<AppCommand>(CHANNELS.appCommand, listener),
  },
  engine: {
    state: () => ipcRenderer.invoke(CHANNELS.engineState),
    onState: (listener) => listen<EngineState>(CHANNELS.engineStateChanged, listener),
    retry: () => ipcRenderer.invoke(CHANNELS.engineRetry),
  },
  background: {
    settings: () => ipcRenderer.invoke(CHANNELS.backgroundSettings),
    change: (settings) => ipcRenderer.invoke(CHANNELS.backgroundChange, settings),
    away: () => ipcRenderer.invoke(CHANNELS.backgroundAway),
    seen: () => ipcRenderer.invoke(CHANNELS.backgroundSeen),
    jobs: () => ipcRenderer.invoke(CHANNELS.backgroundJobs),
    endedRuns: () => ipcRenderer.invoke(CHANNELS.backgroundEndedRuns),
  },
  updates: {
    state: () => ipcRenderer.invoke(CHANNELS.updatesState),
    onState: (listener) => listen<UpdateState>(CHANNELS.updatesStateChanged, listener),
    change: (settings) => ipcRenderer.invoke(CHANNELS.updatesChange, settings),
    look: () => ipcRenderer.invoke(CHANNELS.updatesLook),
    load: () => ipcRenderer.invoke(CHANNELS.updatesLoad),
    install: () => ipcRenderer.invoke(CHANNELS.updatesInstall),
    fromFile: (handle) => ipcRenderer.invoke(CHANNELS.updatesFromFile, handle),
    goBack: () => ipcRenderer.invoke(CHANNELS.updatesGoBack),
    seen: () => ipcRenderer.invoke(CHANNELS.updatesSeen),
  },
  backups: {
    state: () => ipcRenderer.invoke(CHANNELS.backupsState),
    onState: (listener) => listen<BackupState>(CHANNELS.backupsStateChanged, listener),
    make: (handle, choice) => ipcRenderer.invoke(CHANNELS.backupsMake, { handle, choice }),
    schedule: (handle, choice) => ipcRenderer.invoke(CHANNELS.backupsSchedule, { handle, choice }),
    remindLater: () => ipcRenderer.invoke(CHANNELS.backupsRemindLater),
    check: (handle, password) => ipcRenderer.invoke(CHANNELS.backupsCheck, { handle, password }),
    restore: (folder) => ipcRenderer.invoke(CHANNELS.backupsRestore, folder),
    cancel: () => ipcRenderer.invoke(CHANNELS.backupsCancel),
    forget: () => ipcRenderer.invoke(CHANNELS.backupsForget),
  },
  organisation: {
    state: () => ipcRenderer.invoke(CHANNELS.organisationState),
    onState: (listener) => listen<OrganisationState>(CHANNELS.organisationStateChanged, listener),
  },
  diagnostics: {
    open: () => ipcRenderer.invoke(CHANNELS.diagnosticsOpen),
    collect: () => ipcRenderer.invoke(CHANNELS.diagnosticsCollect),
    lines: (section, from) => ipcRenderer.invoke(CHANNELS.diagnosticsLines, { section, from }),
    save: (sections) => ipcRenderer.invoke(CHANNELS.diagnosticsSave, sections),
  },
  servers: {
    state: () => ipcRenderer.invoke(CHANNELS.serversState),
    onState: (listener) => listen<ServersState>(CHANNELS.serversStateChanged, listener),
    look: (address, internal) => ipcRenderer.invoke(CHANNELS.serversLook, { address, internal }),
    add: (server) => ipcRenderer.invoke(CHANNELS.serversAdd, server),
    remove: (id) => ipcRenderer.invoke(CHANNELS.serversRemove, id),
    use: (id) => ipcRenderer.invoke(CHANNELS.serversUse, id),
    signIn: (id, how = {}) => ipcRenderer.invoke(CHANNELS.serversSignIn, { id, ...how }),
    giveCode: (code) => ipcRenderer.invoke(CHANNELS.serversCode, code),
    giveKey: (id, key, sessionOnly) =>
      ipcRenderer.invoke(CHANNELS.serversKey, { id, key, sessionOnly }),
    enterInEmergency: (id, entry) =>
      ipcRenderer.invoke(CHANNELS.serversEmergency, { id, ...entry }),
    cancelSignIn: () => ipcRenderer.invoke(CHANNELS.serversCancel),
    signOut: (id) => ipcRenderer.invoke(CHANNELS.serversSignOut, id),
  },
};

contextBridge.exposeInMainWorld('nx', bridge);

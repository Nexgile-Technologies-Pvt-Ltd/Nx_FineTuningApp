/** Connects each message of the bridge to the part that does the work. */
import { randomUUID } from 'node:crypto';
import { writeFile } from 'node:fs/promises';
import path from 'node:path';

import type { WebContents } from 'electron';

import {
  ALLOWED_REQUEST_HEADERS,
  CHANNELS,
  type ApiRequest,
  type ApiResponse,
  type AppInfo,
  type BackupChoice,
  type BackupState,
  type BackgroundJob,
  type EndedRun,
  type EngineEvent,
  type BackgroundSettings,
  type ChooseOptions,
  type ChooseSaveOptions,
  type DiagnosticsDraft,
  type DiagnosticsSaved,
  type EventBatch,
  MIN_BACKUP_PASSWORD,
  type NotificationRequest,
  type OpenLinkResult,
  type OrganisationState,
  type ScheduleChoice,
  type Theme,
  type UpdateSettings,
  type UpdateState,
} from '../preload/contract';
import { type EngineResponse, REQUEST_CHANNEL } from '../shared/bridge';
import { isForTheApp, problemResponse } from './engine/client';
import { EVENTS_PATH, EventStream, type StreamPlace } from './engine/events';
import type { EngineLink } from './engine/link';
import type { FileHandles } from './file-handles';
import {
  folderName,
  NO_FILES,
  PathForServer,
  putPaths,
  putPathsInText,
  UnknownHandle,
} from './handle-paths';
import type { Bridge } from './ipc';
import { diskProblem, saveWhole } from './save-file';
import { BACKGROUND, type ScreenRequests } from './servers/screens';
import { onServer, type TeamServers } from './servers/servers';
import { safeRoute } from './shell/pages';
import { isVersion } from './updates/release';
import { checkUpdateAddress } from './updates/source';
import {
  boolean,
  bytes,
  InvalidMessage,
  list,
  object,
  oneOf,
  optional,
  record,
  string,
  type Check,
  wholeNumber,
} from './validate';

/** For bytes that the window made itself. Anything bigger comes from the engine with `download`. */
const MAX_WRITE = 50_000_000;

const nothing: Check<undefined> = () => undefined;
const anything: Check<unknown> = (value) => value;

const queryValue: Check<string | number | boolean | null | undefined> = (value, where) => {
  if (value === null || value === undefined || typeof value === 'boolean') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  return string(20_000, { empty: true })(value, where);
};
const query = record<ReturnType<typeof queryValue> | ReturnType<typeof queryValue>[]>(
  (value, where) =>
    Array.isArray(value) ? list(queryValue, 1000)(value, where) : queryValue(value, where),
  100,
);
const headers = record(string(4000, { empty: true }), ALLOWED_REQUEST_HEADERS.length * 2);
const apiPath = string(4000);
const id = string(100);
/** It becomes a part of an address. */
const uuid: Check<string> = (value, where) => {
  const text = id(value, where);
  if (/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(text)) return text;
  throw new InvalidMessage(where, 'the ID of a server');
};

const body: Check<string | Uint8Array> = (value, where) =>
  typeof value === 'string' ? value : bytes(value, where);

const textOrNull: Check<string | null> = (value, where) =>
  value === null ? null : string(50_000_000, { empty: true })(value, where);

const updateAddress: Check<string> = (value, where) => {
  const address = checkUpdateAddress(string(2000, { empty: true })(value, where));
  if (address === null) throw new InvalidMessage(where, 'the HTTPS address of a folder');
  return address;
};
const versionOrNothing: Check<string> = (value, where) => {
  const text = string(20, { empty: true })(value, where);
  if (text !== '' && !isVersion(text)) throw new InvalidMessage(where, 'a version such as 1.2.3');
  return text;
};

const backupPassword = string(1000);
const backupChoice = {
  password: (value: unknown, where: string): string => {
    const text = backupPassword(value, where);
    if ([...text].length >= MIN_BACKUP_PASSWORD) return text;
    throw new InvalidMessage(where, `a password with ${MIN_BACKUP_PASSWORD} characters`);
  },
  withModels: boolean,
};
const orNull =
  <T>(check: Check<T>): Check<T | null> =>
  (value, where) =>
    value === null ? null : check(value, where);

const METHOD = oneOf('GET', 'POST', 'PUT', 'PATCH', 'DELETE');
const apiRequest = object({
  id: optional(id),
  method: optional(METHOD),
  path: apiPath,
  query: optional(query),
  headers: optional(headers),
  body: optional(body),
  json: anything,
});

const filters = optional(list(object({ name: string(100), extensions: list(string(20), 50) }), 20));

export interface HandlerParts {
  link: EngineLink;
  screens: ScreenRequests;
  servers: TeamServers;
  files: FileHandles;
  chooseFiles(options: ChooseOptions): Promise<string[]>;
  chooseSave(options: ChooseSaveOptions): Promise<string | null>;
  notify(request: NotificationRequest): Promise<boolean>;
  openLink(address: string): Promise<OpenLinkResult>;
  info(): AppInfo;
  setTheme(theme: Theme): void;
  background: {
    settings(): BackgroundSettings;
    change(settings: Partial<BackgroundSettings>): void;
    away(): string | null;
    seen(): void;
    jobs(): readonly BackgroundJob[];
    endedRuns(): readonly EndedRun[];
  };
  updates: {
    state(): UpdateState;
    change(settings: Partial<UpdateSettings>): UpdateState;
    look(): Promise<UpdateState>;
    load(): Promise<UpdateState>;
    install(): Promise<UpdateState>;
    fromFile(file: string): Promise<UpdateState>;
    goBack(): Promise<UpdateState>;
    seen(): UpdateState;
  };
  /** A path is null when the app no longer knows the handle. */
  backups: {
    state(): Promise<BackupState>;
    make(target: string | null, choice: BackupChoice): Promise<BackupState>;
    schedule(folder: string | null, choice: ScheduleChoice | null): Promise<BackupState>;
    remindLater(): Promise<BackupState>;
    check(file: string | null, password: string): Promise<BackupState>;
    /** `folder` is null for the usual place. */
    restore(place: { folder: string | null } | null): Promise<BackupState>;
    cancel(): void;
    forget(): BackupState;
  };
  organisation: { state(): OrganisationState };
  diagnostics: {
    open(): void;
    collect(): Promise<DiagnosticsDraft>;
    lines(section: string, from: number): string[];
    save(sections: readonly string[]): Promise<DiagnosticsSaved>;
  };
}

function fileGone(): ApiResponse {
  return problemResponse({
    status: 400,
    code: 'unknown_file',
    detail: 'The app no longer knows which file this is.',
    next_step: 'Choose the file again.',
  });
}

function pathForServer(): ApiResponse {
  return problemResponse({
    status: 400,
    code: 'desktop.path_for_server',
    detail: 'A team server cannot reach files and folders of this computer.',
    next_step: 'Upload the files instead, or do this in a workspace on this computer.',
  });
}

function notForScreens(): ApiResponse {
  return problemResponse({
    status: 404,
    code: 'not_for_screens',
    detail: 'No screen may ask for this.',
    next_step: 'Start the app again.',
  });
}

function readQuery(text: string): Record<string, string[]> {
  const params = new URLSearchParams(text);
  return Object.fromEntries([...params.keys()].map((name) => [name, params.getAll(name)]));
}

/** `events.missed` of the engine: every screen loads its content again. */
const MISSED: EngineEvent = { id: '', topic: 'events.missed', data: {} };

export function connectBridge(bridge: Bridge, parts: HandlerParts): void {
  const { files, link, screens, servers } = parts;

  /** Sends a request after its handles became paths. */
  const send = async (request: ApiRequest, signal?: AbortSignal): Promise<ApiResponse> => {
    const { json, body: raw, ...rest } = request;
    if (isForTheApp(rest.path)) return notForScreens();
    const known = screens.serverFor(rest.headers) === null ? files : NO_FILES;
    try {
      return await screens.request(
        {
          ...rest,
          ...(json === undefined ? {} : { json: putPaths(json, known) }),
          ...(raw === undefined
            ? {}
            : { body: typeof raw === 'string' ? putPathsInText(raw, known) : raw }),
        },
        signal,
      );
    } catch (error) {
      if (error instanceof UnknownHandle) return fileGone();
      if (error instanceof PathForServer) return pathForServer();
      throw error;
    }
  };

  // Requests
  const running = new Map<string, AbortController>();
  bridge.handle(CHANNELS.apiRequest, apiRequest, async (request, from) => {
    const key = `${from.id}:${request.id ?? randomUUID()}`;
    const controller = new AbortController();
    running.set(key, controller);
    try {
      return await send(request as ApiRequest, controller.signal);
    } finally {
      running.delete(key);
    }
  });
  bridge.handle(
    REQUEST_CHANNEL,
    object({ method: METHOD, path: apiPath, body: textOrNull }),
    async ({ method, path: target, body: text }): Promise<EngineResponse> => {
      const at = target.indexOf('?');
      const answer = await send({
        method,
        path: at === -1 ? target : target.slice(0, at),
        query: at === -1 ? {} : readQuery(target.slice(at + 1)),
        headers: { 'content-type': 'application/json' },
        ...(text === null ? {} : { body: text }),
      });
      return {
        status: answer.status,
        contentType: answer.headers['content-type'] ?? '',
        body: new TextDecoder().decode(answer.body),
      };
    },
  );
  bridge.on(CHANNELS.apiCancel, list(id, 1), ([request], from) => {
    running.get(`${from.id}:${request ?? ''}`)?.abort();
  });
  bridge.handle(
    CHANNELS.apiUpload,
    object({
      path: apiPath,
      files: list(object({ field: string(200), handle: id }), 10_000),
      fields: optional(record(string(1_000_000, { empty: true }), 200)),
      headers: optional(headers),
    }),
    async (request) => {
      if (isForTheApp(request.path)) return notForScreens();
      const chosen: { field: string; file: string }[] = [];
      for (const { field, handle } of request.files) {
        const file = files.resolve(handle, 'file');
        if (file === null) return fileGone();
        chosen.push({ field, file });
      }
      return screens.upload(request.path, chosen, request.fields ?? {}, request.headers);
    },
  );
  bridge.handle(
    CHANNELS.apiDownload,
    object({ path: apiPath, query: optional(query), to: id }),
    async (request) => {
      if (isForTheApp(request.path)) return notForScreens();
      const target = files.resolve(request.to, 'save');
      return target === null ? fileGone() : screens.download(request.path, request.query, target);
    },
  );

  // Events
  const streams = new Map<WebContents, Map<string, EventStream>>();
  const closeAll = (from: WebContents): void => {
    for (const stream of streams.get(from)?.values() ?? []) stream.close();
    streams.delete(from);
  };
  const streamsOf = (from: WebContents): Map<string, EventStream> => {
    const known = streams.get(from);
    if (known) return known;
    const created = new Map<string, EventStream>();
    streams.set(from, created);
    from.once('destroyed', () => closeAll(from));
    from.once('render-process-gone', () => closeAll(from));
    // A page that is left or loaded again cannot say goodbye.
    from.on('did-start-navigation', (event) => {
      if (event.isMainFrame && !event.isSameDocument) closeAll(from);
    });
    return created;
  };
  const subscription: Check<{
    name: string;
    filter: { topics?: string[]; lastEventId?: string };
  }> = (value, where) => {
    const [name, filter] = value as unknown[];
    const checked = object({
      topics: optional(list(string(200), 100)),
      lastEventId: optional(string(200)),
    })(filter ?? {}, where);
    return {
      name: id(name, where),
      filter: {
        ...(checked.topics ? { topics: checked.topics } : {}),
        ...(checked.lastEventId ? { lastEventId: checked.lastEventId } : {}),
      },
    };
  };
  bridge.on(CHANNELS.eventsSubscribe, subscription, ({ name, filter }, from) => {
    const mine = streamsOf(from);
    mine.get(name)?.close();
    const send = (batch: Omit<EventBatch, 'subscription'>): void => {
      if (!from.isDestroyed()) from.send(CHANNELS.eventsMessage, { subscription: name, ...batch });
    };
    const server = servers.current;
    const place: StreamPlace =
      server === null ? {} : { path: onServer(server, EVENTS_PATH), headers: BACKGROUND };
    let wasLost = false;
    mine.set(
      name,
      new EventStream(
        link,
        filter,
        {
          onEvents: (events) => send({ events }),
          onState: (state) => {
            // The screens may show copies from before that, so everything is loaded again.
            if (server !== null && state === 'open' && wasLost) send({ events: [MISSED] });
            wasLost = state === 'reconnecting';
            send({ state });
          },
        },
        place,
      ),
    );
  });
  bridge.on(CHANNELS.eventsUnsubscribe, list(id, 1), ([name], from) => {
    const mine = streams.get(from);
    mine?.get(name ?? '')?.close();
    mine?.delete(name ?? '');
  });

  // Files
  bridge.handle(
    CHANNELS.filesChoose,
    object({
      kind: oneOf('file', 'folder'),
      multiple: optional(boolean),
      title: optional(string(200)),
      filters,
    }),
    async (options) => files.addAll(await parts.chooseFiles(options as ChooseOptions)),
  );
  bridge.handle(
    CHANNELS.filesChooseSave,
    object({ title: optional(string(200)), suggestedName: optional(string(200)), filters }),
    async (options) => {
      const file = await parts.chooseSave(options as ChooseSaveOptions);
      return file === null ? null : files.add(file, 'save');
    },
  );
  bridge.handle(CHANNELS.filesDropped, list(string(40_000), 10_000), (dropped) =>
    files.addAll(dropped),
  );
  bridge.handle(CHANNELS.filesWrite, object({ to: id, content: bytes }), async (request) => {
    const { to, content } = request;
    if (content.byteLength > MAX_WRITE) {
      return `The file is larger than ${MAX_WRITE / 1_000_000} MB. Export a smaller part.`;
    }
    const target = files.resolve(to, 'save');
    if (target === null)
      return 'The app no longer knows where to save this. Choose the place again.';
    try {
      await saveWhole(target, (partial) => writeFile(partial, content, { flag: 'wx' }));
      return null;
    } catch (error) {
      const { detail, next_step } = diskProblem(error);
      return `${detail} ${next_step}`;
    }
  });
  bridge.handle(CHANNELS.filesRelease, list(id, 100_000), (ids) => files.release(ids));

  // The rest
  bridge.handle(
    CHANNELS.notificationsShow,
    object({
      title: string(200),
      body: string(2000, { empty: true }),
      route: optional((value, where) => safeRoute(string(2000)(value, where))),
    }),
    (request) => parts.notify(request as NotificationRequest),
  );
  bridge.handle(CHANNELS.appInfo, nothing, () => parts.info());
  bridge.handle(CHANNELS.appOpenLink, string(10_000), (address) => parts.openLink(address));
  bridge.handle(CHANNELS.appSetTheme, oneOf('system', 'light', 'dark'), (theme) =>
    parts.setTheme(theme),
  );
  bridge.handle(CHANNELS.engineState, nothing, () => link.state());
  bridge.handle(CHANNELS.engineRetry, nothing, () => link.retry());

  // Work without a window
  bridge.handle(CHANNELS.backgroundSettings, nothing, () => parts.background.settings());
  bridge.handle(
    CHANNELS.backgroundChange,
    object({
      keepAwake: optional(oneOf('always', 'plugged_in', 'never')),
      startAtLogin: optional(boolean),
    }),
    (settings) => {
      parts.background.change(settings as Partial<BackgroundSettings>);
      return parts.background.settings();
    },
  );
  bridge.handle(CHANNELS.backgroundAway, nothing, () => parts.background.away());
  bridge.handle(CHANNELS.backgroundSeen, nothing, () => parts.background.seen());
  bridge.handle(CHANNELS.backgroundJobs, nothing, () => parts.background.jobs());
  bridge.handle(CHANNELS.backgroundEndedRuns, nothing, () => parts.background.endedRuns());

  // Updates
  const { updates } = parts;
  bridge.handle(CHANNELS.updatesState, nothing, () => updates.state());
  bridge.handle(
    CHANNELS.updatesChange,
    object({
      mode: optional(oneOf('automatic', 'ask', 'off')),
      address: optional(updateAddress),
      delayDays: optional(wholeNumber(0, 365)),
      stayOn: optional(versionOrNothing),
    }),
    (settings) => updates.change(settings as Partial<UpdateSettings>),
  );
  bridge.handle(CHANNELS.updatesLook, nothing, () => updates.look());
  bridge.handle(CHANNELS.updatesLoad, nothing, () => updates.load());
  bridge.handle(CHANNELS.updatesInstall, nothing, () => updates.install());
  bridge.handle(CHANNELS.updatesFromFile, id, (handle) => {
    const file = files.resolve(handle, 'file');
    return file === null ? updates.state() : updates.fromFile(file);
  });
  bridge.handle(CHANNELS.updatesGoBack, nothing, () => updates.goBack());
  bridge.handle(CHANNELS.updatesSeen, nothing, () => updates.seen());

  // Backups
  const { backups } = parts;
  bridge.handle(CHANNELS.backupsState, nothing, () => backups.state());
  bridge.handle(
    CHANNELS.backupsMake,
    object({ handle: orNull(id), choice: object(backupChoice) }),
    ({ handle, choice }) =>
      backups.make(handle === null ? null : files.resolve(handle, 'save'), choice),
  );
  bridge.handle(
    CHANNELS.backupsSchedule,
    object({
      handle: orNull(id),
      choice: orNull(object({ ...backupChoice, every: oneOf('day', 'week') })),
    }),
    ({ handle, choice }) =>
      backups.schedule(handle === null ? null : files.resolve(handle, 'folder'), choice),
  );
  bridge.handle(CHANNELS.backupsRemindLater, nothing, () => backups.remindLater());
  bridge.handle(
    CHANNELS.backupsCheck,
    object({ handle: id, password: backupPassword }),
    ({ handle, password }) => backups.check(files.resolve(handle, 'file'), password),
  );
  bridge.handle(
    CHANNELS.backupsRestore,
    orNull(object({ handle: id, child: string(200) })),
    (folder) => {
      if (folder === null) return backups.restore({ folder: null });
      const parent = files.resolve(folder.handle, 'folder');
      const name = folderName(folder.child);
      return backups.restore(parent === null ? null : { folder: path.join(parent, name) });
    },
  );
  bridge.handle(CHANNELS.backupsCancel, nothing, () => backups.cancel());
  bridge.handle(CHANNELS.backupsForget, nothing, () => backups.forget());

  // Team servers
  const words = string(2000);
  bridge.handle(CHANNELS.serversState, nothing, () => servers.state());
  bridge.handle(
    CHANNELS.serversLook,
    object({ address: words, internal: boolean }),
    ({ address, internal }) => servers.look(address, internal),
  );
  bridge.handle(
    CHANNELS.serversAdd,
    object({ address: words, name: string(200, { empty: true }), internal: boolean }),
    (server) => servers.add(server),
  );
  bridge.handle(CHANNELS.serversRemove, uuid, (server) => servers.remove(server));
  bridge.handle(CHANNELS.serversUse, orNull(uuid), (server) => servers.use(server));
  bridge.handle(
    CHANNELS.serversSignIn,
    object({
      id: uuid,
      login: optional(id),
      byCode: optional(boolean),
      sessionOnly: optional(boolean),
    }),
    ({ id: server, ...how }) => servers.signIn(server, how),
  );
  bridge.handle(CHANNELS.serversCode, words, (code) => servers.giveCode(code));
  bridge.handle(
    CHANNELS.serversKey,
    object({ id: uuid, key: string(4000), sessionOnly: boolean }),
    ({ id: server, key, sessionOnly }) => servers.giveKey(server, key, sessionOnly),
  );
  bridge.handle(
    CHANNELS.serversEmergency,
    object({ id: uuid, code: words, name: words, why: words }),
    ({ id: server, ...entry }) => servers.enterInEmergency(server, entry),
  );
  bridge.handle(CHANNELS.serversCancel, nothing, () => servers.cancelSignIn());
  bridge.handle(CHANNELS.serversSignOut, uuid, (server) => servers.signOut(server));

  bridge.handle(CHANNELS.organisationState, nothing, () => parts.organisation.state());

  // The file for support
  const { diagnostics } = parts;
  bridge.handle(CHANNELS.diagnosticsOpen, nothing, () => diagnostics.open());
  bridge.handle(CHANNELS.diagnosticsCollect, nothing, () => diagnostics.collect());
  bridge.handle(
    CHANNELS.diagnosticsLines,
    object({ section: id, from: wholeNumber(0, 100_000_000) }),
    ({ section, from }) => diagnostics.lines(section, from),
  );
  bridge.handle(CHANNELS.diagnosticsSave, list(id, 100), (sections) => diagnostics.save(sections));
}

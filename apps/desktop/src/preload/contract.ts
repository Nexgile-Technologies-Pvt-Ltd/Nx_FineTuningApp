/**
 * The bridge between the screens and the main process.
 *
 * This is the only way out of the window. Screens reach it as `window.nx`. It is missing
 * when they run in an ordinary browser (`nx dev --web`). Import the types from this file,
 * never from `electron`:
 *
 *   import type { NxBridge } from '../../preload/contract'
 *
 * Nothing in this file may import Electron or Node, because the screens, the
 * preload script and the main process all use it.
 */
import type { Bridge } from '../shared/bridge';

/** Where the app's own files live. The window shows this origin and no other. */
export const APP_SCHEME = 'nx-app';
export const APP_HOST = 'app';
export const APP_ORIGIN = `${APP_SCHEME}://${APP_HOST}`;

/** Names of the messages between the preload script and the main process. */
export const CHANNELS = {
  apiRequest: 'nx:api:request',
  apiCancel: 'nx:api:cancel',
  apiUpload: 'nx:api:upload',
  apiDownload: 'nx:api:download',
  eventsSubscribe: 'nx:events:subscribe',
  eventsUnsubscribe: 'nx:events:unsubscribe',
  eventsMessage: 'nx:events:message',
  filesChoose: 'nx:files:choose',
  filesChooseSave: 'nx:files:choose-save',
  filesDropped: 'nx:files:dropped',
  filesRelease: 'nx:files:release',
  filesWrite: 'nx:files:write',
  notificationsShow: 'nx:notifications:show',
  appInfo: 'nx:app:info',
  appOpenLink: 'nx:app:open-link',
  appSetTheme: 'nx:app:set-theme',
  appCommand: 'nx:app:command',
  engineState: 'nx:engine:state',
  engineStateChanged: 'nx:engine:state-changed',
  engineRetry: 'nx:engine:retry',
  backgroundSettings: 'nx:background:settings',
  backgroundChange: 'nx:background:change',
  backgroundAway: 'nx:background:away',
  backgroundSeen: 'nx:background:seen',
  backgroundJobs: 'nx:background:jobs',
  backgroundEndedRuns: 'nx:background:ended-runs',
  updatesState: 'nx:updates:state',
  updatesStateChanged: 'nx:updates:state-changed',
  updatesChange: 'nx:updates:change',
  updatesLook: 'nx:updates:look',
  updatesLoad: 'nx:updates:load',
  updatesInstall: 'nx:updates:install',
  updatesFromFile: 'nx:updates:from-file',
  updatesGoBack: 'nx:updates:go-back',
  updatesSeen: 'nx:updates:seen',
  backupsState: 'nx:backups:state',
  backupsStateChanged: 'nx:backups:state-changed',
  backupsMake: 'nx:backups:make',
  backupsSchedule: 'nx:backups:schedule',
  backupsRemindLater: 'nx:backups:remind-later',
  backupsCheck: 'nx:backups:check',
  backupsRestore: 'nx:backups:restore',
  backupsCancel: 'nx:backups:cancel',
  backupsForget: 'nx:backups:forget',
  diagnosticsOpen: 'nx:diagnostics:open',
  diagnosticsCollect: 'nx:diagnostics:collect',
  diagnosticsLines: 'nx:diagnostics:lines',
  diagnosticsSave: 'nx:diagnostics:save',
  organisationState: 'nx:organisation:state',
  organisationStateChanged: 'nx:organisation:state-changed',
  serversState: 'nx:servers:state',
  serversStateChanged: 'nx:servers:state-changed',
  serversLook: 'nx:servers:look',
  serversAdd: 'nx:servers:add',
  serversRemove: 'nx:servers:remove',
  serversUse: 'nx:servers:use',
  serversSignIn: 'nx:servers:sign-in',
  serversCode: 'nx:servers:code',
  serversKey: 'nx:servers:key',
  serversEmergency: 'nx:servers:emergency',
  serversCancel: 'nx:servers:cancel',
  serversSignOut: 'nx:servers:sign-out',
} as const;

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export type QueryValue = string | number | boolean | null | undefined;

export interface ApiRequest {
  /** A name you choose, so that `api.cancel` can stop this request. */
  id?: string;
  method?: HttpMethod;
  /** Starts with `/api/v1/`. Put the query in `query`, not here. */
  path: string;
  query?: Record<string, QueryValue | readonly QueryValue[]>;
  /** Only the names in `ALLOWED_REQUEST_HEADERS` are passed on. */
  headers?: Record<string, string>;
  /** A string or bytes are sent as they are. Use `json` for anything else. */
  body?: string | Uint8Array;
  json?: unknown;
}

export interface ApiResponse {
  status: number;
  ok: boolean;
  headers: Record<string, string>;
  body: Uint8Array;
}

/** The error format of the API (docs/architecture.md, "Conventions"). */
export interface Problem {
  type?: string;
  title?: string;
  status: number;
  code: string;
  detail: string;
  next_step: string;
}

export const ALLOWED_REQUEST_HEADERS = [
  'accept',
  'content-type',
  'idempotency-key',
  'if-match',
  'if-none-match',
  'range',
] as const;

/**
 * While the user works on a team server, every request goes there. With this header (any value), it goes to
 * the engine on this computer all the same, for example for the list of the workspaces.
 */
export const ON_THIS_COMPUTER = 'x-nx-on-this-computer';
/** The team server did not answer. This is what it said at the time in this header. */
export const COPY_OF = 'x-nx-copy-of';

/**
 * A file or folder that the user chose. The window never learns where it is: `id`
 * is a random name for it that only the main process can turn into a path.
 *
 * Where the engine needs the path of a chosen file or folder in the JSON of a request,
 * write `{ $handle: id }` there, or `{ $handle: id, child: 'Name' }` for a folder inside a
 * chosen folder. The main process puts the path in its place, and answers
 * with the problem `unknown_file` when it does not know the handle.
 */
export interface FileHandle {
  id: string;
  kind: 'file' | 'folder' | 'save';
  /** The last part of the path, for showing on the screen. It comes from outside: treat it as text. */
  name: string;
  /** In bytes. Only for `kind: 'file'`. */
  size?: number;
  /**
   * The free space at the place of a `kind: 'save'` when the user chose it, or nothing when
   * the system does not say. A file that is replaced stays until the new one is complete, so
   * the new one needs its full size.
   */
  freeBytes?: number;
}

export interface FileFilter {
  name: string;
  /** Without the dot, for example `pdf`. */
  extensions: string[];
}

export interface ChooseOptions {
  kind: 'file' | 'folder';
  multiple?: boolean;
  title?: string;
  filters?: FileFilter[];
}

export interface ChooseSaveOptions {
  title?: string;
  suggestedName?: string;
  filters?: FileFilter[];
}

export interface UploadRequest {
  path: string;
  /** Files are streamed from disk, so their size does not matter. */
  files: { field: string; handle: string }[];
  fields?: Record<string, string>;
  headers?: Record<string, string>;
}

export interface DownloadRequest {
  path: string;
  query?: ApiRequest['query'];
  /** The id of a handle with `kind: 'save'`. */
  to: string;
}

export interface EventFilter {
  /** Topics to listen to. `jobs` also matches `jobs.progress`. Leave it out for all topics. */
  topics?: string[];
  /** Replay everything after this event first. */
  lastEventId?: string;
}

export interface EngineEvent {
  id: string;
  topic: string;
  data: unknown;
}

export type EventStreamState = 'open' | 'reconnecting';

export interface EventBatch {
  subscription: string;
  events?: EngineEvent[];
  state?: EventStreamState;
}

export interface NotificationRequest {
  title: string;
  body: string;
  /** The screen to open when the user clicks the notification, for example `/jobs/123`. */
  route?: string;
}

export type OpenLinkResult =
  | { opened: true }
  | { opened: false; reason: 'not_allowed' | 'user_declined' | 'busy' | 'failed'; detail: string };

export type Theme = 'system' | 'light' | 'dark';

export interface AppInfo {
  name: string;
  version: string;
  platform: 'win32' | 'darwin' | 'linux';
  arch: string;
  /** False for a development or test build. */
  packaged: boolean;
  /** True when the installer carries no signature of the company. The window title says so too. */
  testBuild: boolean;
  theme: Theme;
  capabilities: {
    /** False on a Linux desktop without a notification service. Hide the option then. */
    notifications: boolean;
    /** False on a Linux desktop without a tray. Hide the option then. */
    tray: boolean;
  };
}

/** Something the user chose in a menu, a notification or the tray. */
export type AppCommand = { command: 'navigate'; route: string };

export type EngineStatus = 'starting' | 'ready' | 'restarting' | 'failed' | 'stopping' | 'stopped';

export interface EngineState {
  status: EngineStatus;
  /** How often the app has tried since the engine last worked. */
  attempt: number;
  progress?: { step: string; done?: number; total?: number };
  /** Set when `status` is `failed`. */
  problem?: Problem & { steps?: string[] };
}

/** When the computer stays awake while a job works. */
export type KeepAwake = 'always' | 'plugged_in' | 'never';

/** A job or a training run that works, waits or is paused, for the small window. */
export interface BackgroundJob {
  id: string;
  title: string;
  state: string;
  done: string | null;
  total: string | null;
  /** The screen that shows it. Null for one that has none of its own. */
  screen_path: string | null;
}

/** A training run that ended while no window was open. The list of jobs in the engine does not have those. */
export interface EndedRun {
  id: string;
  title: string;
  state: 'succeeded' | 'failed';
  reason: string | null;
  next_step: string | null;
  screen_path: string | null;
  finished_at: string;
}

/** How jobs go on without a window. */
export interface BackgroundSettings {
  keepAwake: KeepAwake;
  /** Null in a development build, which cannot start by itself. */
  startAtLogin: boolean | null;
}

/** `automatic` loads a new version and installs it when the app quits. `ask` only says that there is one. */
export type UpdateMode = 'automatic' | 'ask' | 'off';

export interface UpdateSettings {
  mode: UpdateMode;
  /** The HTTPS address of the folder that holds the releases. Empty when nobody has set one. */
  address: string;
  /** Leave a new version alone until it is this many days old. */
  delayDays: number;
  /** Take no version after this one. Empty for no limit. */
  stayOn: string;
}

/** A newer version that carries our signature. */
export interface FoundUpdate {
  version: string;
  builtAt: string;
  /** Null when the release has no installer for this computer. */
  file: { name: string; size: number } | null;
  /** Why the app does not take it by itself. */
  held: 'delay' | 'stay_on' | 'did_not_work' | null;
}

/** Something about versions that the user has not seen yet. */
export type UpdateNews =
  | { kind: 'updated'; from: string; to: string }
  | { kind: 'not_installed'; from: string; to: string }
  | {
      kind: 'went_back';
      from: string;
      to: string;
      /** False when the app did it by itself, because the new version did not work. */
      asked: boolean;
      /** The error of the new version. */
      reason: string;
      /** The workspaces that were put back to the copy from before the update. */
      restored: { name: string; copyFrom: string }[];
      /** The workspaces that this version still cannot open. */
      failed: string[];
    };

export interface UpdateState {
  version: string;
  settings: UpdateSettings;
  /** Why this copy of the app cannot replace itself. */
  blocked: 'organisation' | 'development' | 'administrator' | 'unsigned' | 'no_keys' | null;
  /** `ready`: the new version is on this computer and was checked. */
  step: 'idle' | 'looking' | 'loading' | 'ready' | 'installing';
  progress: { done: number; total: number } | null;
  lastLook: string | null;
  found: FoundUpdate | null;
  /** The user wants it, so it is installed as soon as the app quits. */
  agreed: boolean;
  /** Why the last step did not work. The version that runs now is not affected. */
  problem: Problem | null;
  /** The version that this computer can go back to. */
  previous: { version: string; updatedAt: string } | null;
  news: UpdateNews | null;
}

/** A base model of the workspace. */
export interface BackupModel {
  name: string;
  bytes: number;
  /** False when it did not come from a repository, so the app cannot load it again. */
  canLoadAgain: boolean;
}

/** A password for backups has at least this many characters. */
export const MIN_BACKUP_PASSWORD = 12;

export interface BackupChoice {
  password: string;
  /** Put the base models into the file as well. */
  withModels: boolean;
}

export interface ScheduleChoice extends BackupChoice {
  every: 'day' | 'week';
}

/** Backups that the app makes by itself, into one folder. It keeps the last three. */
export interface BackupSchedule {
  every: 'day' | 'week';
  withModels: boolean;
  /** Only the name of the folder. */
  folder: string;
  /** Why the last one was not made. */
  problem: Problem | null;
}

/** What a restore would bring, or has brought. */
export interface BackupContent {
  /** The version of the app that made the backup. */
  app: string;
  madeAt: string;
  /** The name of the workspace. */
  name: string;
  bytes: number;
  leftOut: BackupModel[];
}

export interface BackupState {
  /** False when this version cannot make backups yet. Then no screen says anything about them. */
  available: boolean;
  /** The open workspace. Null when there is none, and then there is nothing to back up. */
  workspace: { id: string; name: string } | null;
  /** The base models that this workspace uses. */
  models: BackupModel[];
  /** The last backup that was finished. The app cannot know whether the file is still there. */
  last: { at: string; name: string; bytes: number; leftOut: BackupModel[] } | null;
  /** The last backup is more than 7 days old, and the user did not ask for quiet. */
  remind: boolean;
  /** False when this computer has no safe place for what the password became. */
  canSchedule: boolean;
  schedule: BackupSchedule | null;
  work: {
    step: 'saving' | 'checking' | 'restoring' | 'opening';
    /** In bytes. */
    progress: { done: number; total: number } | null;
    /** What keeps the restored workspace from opening. It opens as soon as that is over. */
    waitingFor: string | null;
  } | null;
  /** Why the last step did not work. */
  problem: Problem | null;
  /** The backup that was read as a whole, and can be restored now. */
  checked: BackupContent | null;
  restored: {
    workspaceId: string;
    /** Passwords and keys that are not on this computer. `route` is the screen to enter it on. */
    secrets: { label: string; route: string | null }[];
    /** This computer cannot keep the key of the workspace, and there is no recovery key yet. */
    needsRecoveryKey: boolean;
    leftOut: BackupModel[];
  } | null;
}

/** What an organisation can set for its computers. `apps/desktop/build/organisation/README.md` explains each one. */
export type ManagedName =
  | 'UpdateMode'
  | 'UpdateAddress'
  | 'UpdateDelayDays'
  | 'AllowedHosts'
  | 'ModelStore'
  | 'TeamServer'
  | 'BackupFolder';

export interface ManagedSetting {
  name: ManagedName;
  /** An empty text or list means none. */
  value: string | number | readonly string[];
  /** False when the organisation has set something that does not work. Then `value` is the safe choice. */
  isValid: boolean;
}

export interface OrganisationState {
  /** Nobody can change these in the app. Empty on a computer that nobody manages. */
  settings: readonly ManagedSetting[];
  /** The organisation has changed something since the app started. It counts from the next start. */
  isChanged: boolean;
  /** Another version was installed over this one while it runs, so parts of it may be gone. */
  isReplaced: boolean;
}

/** One file inside the diagnostics file. */
export interface DiagnosticsSection {
  name: string;
  title: string;
  /** What is in it, in a sentence or two. */
  about: string;
  file: string;
  /** How many lines it has. */
  lines: number;
}

export interface DiagnosticsDraft {
  sections: DiagnosticsSection[];
  /** `lines` gives at most this many at once. */
  page: number;
}

/** Without a problem, the user has cancelled. */
export type DiagnosticsSaved =
  { saved: true; problem: null } | { saved: false; problem: Problem | null };

/** A team server that the user has added to the open workspace. */
export interface TeamServer {
  id: string;
  /** The organisation has set it, so the user cannot remove it. */
  isManaged: boolean;
  name: string;
  address: string;
  version: string;
  /** `key`: the server has one key for all who use it. */
  signIn: 'people' | 'key';
  isSignedIn: boolean;
  /** Who is signed in. Null for a server with one key. */
  person: string | null;
  /** When the session ends at the latest, as an ISO date. */
  endsAt: string | null;
}

/** What a server says about itself before it is added. */
export interface ServerFound {
  address: string;
  version: string;
  signIn: 'people' | 'key';
  /** Nobody has signed in there as an admin yet. */
  needsSetup: boolean;
}

export interface ServerSignIn {
  /** The ID of the server. */
  server: string;
  /**
   * - `ended`: the session is over while the user works. The app waits for them to begin.
   * - `asking`: the app asks the server, or gives it the answer of the browser.
   * - `choose`: the server knows several login services, or none yet.
   * - `browser`: the user signs in there, and the browser comes back by itself.
   * - `code`: the browser shows a code, which the user enters here.
   * - `key`: the user enters the key of the server.
   * - `failed`: see `problem`.
   */
  step: 'ended' | 'asking' | 'choose' | 'browser' | 'code' | 'key' | 'failed';
  logins: { id: string; name: string }[];
  needsSetup: boolean;
  /** The page for the browser, for somebody who has to open it by hand. */
  url: string | null;
  /** With `failed`. */
  problem: Problem | null;
}

export interface ServersState {
  /** Where the screens work: the ID of a server, or null for this computer. */
  current: string | null;
  servers: readonly TeamServer[];
  signIn: ServerSignIn | null;
  /** The server does not answer, and the screens show what they loaded at this time. An ISO date. */
  copyOf: string | null;
}

/** Either the value, or why there is none. */
export type Answered<T> = { value: T; problem: null } | { value: null; problem: Problem };

export type Unsubscribe = () => void;

/** `request` of the shared bridge carries text only. `api` also carries files, bytes and cancelling. */
export interface NxBridge extends Bridge {
  api: {
    /**
     * Sends a request to the engine. It always resolves: when the engine cannot be
     * reached, `status` is 503 and the body is a `Problem` with a next step.
     */
    request(request: ApiRequest): Promise<ApiResponse>;
    /** Stops a request that was sent with this `id`. `bridgeFetch` does it for you. */
    cancel(id: string): void;
    upload(request: UploadRequest): Promise<ApiResponse>;
    download(request: DownloadRequest): Promise<ApiResponse>;
  };
  events: {
    /** Listens until the returned function is called. A lost connection is made again, without missing or repeating events. */
    subscribe(
      filter: EventFilter,
      onEvent: (event: EngineEvent) => void,
      onState?: (state: EventStreamState) => void,
    ): Unsubscribe;
  };
  files: {
    /** Resolves to an empty list when the user cancels. */
    choose(options: ChooseOptions): Promise<FileHandle[]>;
    /** Resolves to null when the user cancels. */
    chooseSave(options: ChooseSaveOptions): Promise<FileHandle | null>;
    /** Turns files that the user dropped on the window into handles. */
    fromDrop(files: readonly File[]): Promise<FileHandle[]>;
    release(ids: readonly string[]): Promise<void>;
    /**
     * Saves bytes that a screen made, for example a picture of a chart, to a handle with
     * `kind: 'save'`. At most 50 MB. Rejects with a sentence that the user can act on.
     * It has a question mark because the fakes of some screens do not have it yet. The app always has it.
     */
    write?(id: string, content: Uint8Array): Promise<void>;
  };
  notifications: {
    /** Resolves to false when the computer cannot show notifications. */
    show(request: NotificationRequest): Promise<boolean>;
  };
  app: {
    info(): Promise<AppInfo>;
    /** Asks the user, then opens the address in their own browser. */
    openLink(url: string): Promise<OpenLinkResult>;
    setTheme(theme: Theme): Promise<void>;
    onCommand(listener: (command: AppCommand) => void): Unsubscribe;
  };
  engine: {
    state(): Promise<EngineState>;
    onState(listener: (state: EngineState) => void): Unsubscribe;
    /** Tries again after `failed`. */
    retry(): Promise<void>;
  };
  background: {
    settings(): Promise<BackgroundSettings>;
    /** Changes only what is given, and resolves to all settings as they are now. */
    change(settings: Partial<BackgroundSettings>): Promise<BackgroundSettings>;
    /** Since when no window was open while jobs worked, as an ISO date, or null. */
    away(): Promise<string | null>;
    /** The user has seen what happened in that time. */
    seen(): Promise<void>;
    /** What the app knew a moment ago, without a question to the engine. */
    jobs(): Promise<readonly BackgroundJob[]>;
    /** Since the time that `away` says. The app forgets them with `seen`, and when it quits. */
    endedRuns(): Promise<readonly EndedRun[]>;
  };
  /** Every call resolves to the state as it is then. A step that fails sets `problem`. */
  updates: {
    state(): Promise<UpdateState>;
    onState(listener: (state: UpdateState) => void): Unsubscribe;
    change(settings: Partial<UpdateSettings>): Promise<UpdateState>;
    /** Asks the update address now. It does nothing while updates are off. */
    look(): Promise<UpdateState>;
    /** Loads and checks the version that was found. */
    load(): Promise<UpdateState>;
    /** Quits, installs the version that is ready, and starts it. Asks first when jobs are working. */
    install(): Promise<UpdateState>;
    /** Takes an installer that the user chose, with `release.json` and `release.json.sig` beside it. */
    fromFile(handle: string): Promise<UpdateState>;
    /** Quits, installs the previous version, and starts it. */
    goBack(): Promise<UpdateState>;
    /** The user has seen the news. */
    seen(): Promise<UpdateState>;
  };
  /** Like `updates`: every call resolves to the state as it is then. One thing goes on at a time. */
  backups: {
    state(): Promise<BackupState>;
    onState(listener: (state: BackupState) => void): Unsubscribe;
    /** Saves a backup of the open workspace to a handle with `kind: 'save'`. Null when the organisation has set the place. */
    make(handle: string | null, choice: BackupChoice): Promise<BackupState>;
    /** Makes backups into a folder by itself from now on. No choice stops it. No folder when the organisation has set one. */
    schedule(handle: string | null, choice: ScheduleChoice | null): Promise<BackupState>;
    /** No reminder for the next 7 days. */
    remindLater(): Promise<BackupState>;
    /** Reads a whole backup and changes nothing. Then `checked` says what is in it. */
    check(handle: string, password: string): Promise<BackupState>;
    /** Restores the backup that was checked as a new workspace, and opens it. Null for the usual place. */
    restore(folder: { handle: string; child: string } | null): Promise<BackupState>;
    /** Stops what is going on. What was unfinished is removed. */
    cancel(): Promise<void>;
    /** The user is done with the backup that was checked or restored. */
    forget(): Promise<BackupState>;
  };
  /** What the organisation has set on this computer. */
  organisation: {
    state(): Promise<OrganisationState>;
    onState(listener: (state: OrganisationState) => void): Unsubscribe;
  };
  /** The file for support. Its window works without the engine and without the screens. */
  diagnostics: {
    /** Opens the window that shows the file before it is saved. A screen needs nothing else. */
    open(): Promise<void>;
    /** Collects the facts. What `lines` shows and `save` saves is what was collected last. */
    collect(): Promise<DiagnosticsDraft>;
    lines(section: string, from: number): Promise<string[]>;
    /** Asks the user where, and saves only these sections. */
    save(sections: readonly string[]): Promise<DiagnosticsSaved>;
  };
  /** The team servers of the open workspace. The app keeps their keys, so no screen ever sees one again. */
  servers: {
    state(): Promise<ServersState>;
    onState(listener: (state: ServersState) => void): Unsubscribe;
    /** Checks the certificate and the version. `internal`: the user says yes to an address inside the network. */
    look(address: string, internal: boolean): Promise<Answered<ServerFound>>;
    add(server: {
      address: string;
      name: string;
      internal: boolean;
    }): Promise<Answered<TeamServer>>;
    /** Signs out there too. */
    remove(id: string): Promise<Answered<null>>;
    /** Works on this server from now on, or on this computer with null. The window starts again. */
    use(id: string | null): Promise<void>;
    /**
     * Begins to sign in, or begins again. Follow it in the state. A sign-in to another server than the
     * current one opens that server at the end.
     */
    signIn(
      id: string,
      how?: { login?: string; byCode?: boolean; sessionOnly?: boolean },
    ): Promise<void>;
    /** The code that the browser has shown. Like the next two, it resolves to a problem that belongs to the form. */
    giveCode(code: string): Promise<Answered<null>>;
    /** The key of a server with one key, or the code for the first setup. */
    giveKey(id: string, key: string, sessionOnly: boolean): Promise<Answered<null>>;
    /** When the login service of the company does not work. */
    enterInEmergency(
      id: string,
      entry: { code: string; name: string; why: string },
    ): Promise<Answered<null>>;
    /** Whatever waited for the sign-in fails now. */
    cancelSignIn(): Promise<void>;
    /** `endedThere` is false when the server did not answer. */
    signOut(id: string): Promise<Answered<{ endedThere: boolean }>>;
  };
}

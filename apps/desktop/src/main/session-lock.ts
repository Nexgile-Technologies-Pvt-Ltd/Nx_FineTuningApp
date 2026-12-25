/**
 * Takes the network and every other power away from the window.
 *
 * The content security policy already stops a page from connecting anywhere. The locks
 * here hold even if a page gets around that policy, and each one works by itself.
 */
import type { Session, WebContents, WebPreferences } from 'electron';

import { APP_ORIGIN } from '../preload/contract';

/** Port 9 is the "discard" service. Nothing answers there on a normal computer. */
const DEAD_PROXY = 'http=127.0.0.1:9;https=127.0.0.1:9;socks=127.0.0.1:9';

/**
 * What a page may do. These are Electron's defaults. They are written out because everything
 * rests on them.
 */
export const PAGE_RIGHTS = {
  contextIsolation: true,
  sandbox: true,
  nodeIntegration: false,
  nodeIntegrationInWorker: false,
  nodeIntegrationInSubFrames: false,
  webSecurity: true,
  allowRunningInsecureContent: false,
  experimentalFeatures: false,
  webviewTag: false,
  spellcheck: false,
  // A file dropped beside a drop zone must not replace the page.
  navigateOnDragDrop: false,
} as const satisfies WebPreferences;

export function isAllowedRequest(address: string, developmentServer: URL | null): boolean {
  let url: URL;
  try {
    url = new URL(address);
  } catch {
    return false;
  }
  if (url.protocol === 'data:' || url.protocol === 'devtools:') return true;
  // The origin of a `blob:` address is the page that made it.
  if (url.protocol === 'blob:') return url.pathname.startsWith(`${APP_ORIGIN}/`);
  if (`${url.protocol}//${url.host}` === APP_ORIGIN) return true;
  // Live reload of the development server. The pages themselves come through nx-app://.
  return (
    developmentServer !== null && url.protocol === 'ws:' && url.host === developmentServer.host
  );
}

export async function lockSession(session: Session, developmentServer: URL | null): Promise<void> {
  // First of all: Chromium fetches a dictionary from Google for each new session. Turning the
  // spell checker off is not enough, because the download waits for the disk only. Without a
  // language nothing is left to fetch. macOS uses its own spell checker and has no such call.
  if (process.platform !== 'darwin') session.setSpellCheckerLanguages([]);
  session.setSpellCheckerEnabled(false);

  session.webRequest.onBeforeRequest((details, callback) => {
    callback({ cancel: !isAllowedRequest(details.url, developmentServer) });
  });

  // Anything that `webRequest` does not see, such as a connection opened in advance,
  // goes to an address where nothing listens. `<-loopback>` includes this computer.
  await session.setProxy(
    developmentServer
      ? { mode: 'direct' }
      : { mode: 'fixed_servers', proxyRules: DEAD_PROXY, proxyBypassRules: '<-loopback>' },
  );

  // Camera, microphone, location, USB and the rest. Copying to the clipboard is the one
  // thing a screen may do, and only after a click, which Chromium checks.
  session.setPermissionRequestHandler((_contents, permission, callback) => {
    callback(permission === 'clipboard-sanitized-write');
  });
  session.setPermissionCheckHandler(
    (_contents, permission, origin) =>
      permission === 'clipboard-sanitized-write' && origin.replace(/\/$/, '') === APP_ORIGIN,
  );
  session.setDevicePermissionHandler(() => false);
  session.setDisplayMediaRequestHandler((_request, callback) => callback(null));

  // Files are saved through the bridge, where the user picks the place.
  session.on('will-download', (event) => event.preventDefault());
}

export interface ContentsRules {
  openLink(address: string): void;
}

/** Rules for each page, frame and window, whoever makes it. */
export function lockContents(contents: WebContents, rules: ContentsRules): void {
  contents.setWebRTCIPHandlingPolicy('disable_non_proxied_udp');

  const stayInside = (event: { preventDefault(): void }, address: string): void => {
    if (isAppPage(address)) return;
    event.preventDefault();
    rules.openLink(address);
  };
  contents.on('will-navigate', (event) => stayInside(event, event.url));
  contents.on('will-redirect', (event) => stayInside(event, event.url));
  contents.on('will-frame-navigate', (event) => {
    if (!event.isMainFrame) event.preventDefault();
  });
  contents.on('will-attach-webview', (event) => event.preventDefault());
  contents.setWindowOpenHandler(({ url }) => {
    if (!isAppPage(url)) rules.openLink(url);
    return { action: 'deny' };
  });
}

export function isAppPage(address: string): boolean {
  try {
    const url = new URL(address);
    return `${url.protocol}//${url.host}` === APP_ORIGIN;
  } catch {
    return false;
  }
}

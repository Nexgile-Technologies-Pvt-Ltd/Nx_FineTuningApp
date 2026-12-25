/**
 * Links that open a screen of this app, as messages by email, Slack and Teams hold them:
 *
 *     nx-finetuningapp://open?path=%2Ftraining%2F1
 *     nx-finetuningapp://open?path=%2Ftraining%2F1&server=https%3A%2F%2Fnx.example.com
 *
 * Any web page can use such a link too. So it names a screen, and never does anything there. The installers
 * tell the system about the scheme (`build/electron-builder.mjs`, `build/windows/installer.nsh`).
 *
 * On Windows, a link could try to add switches after a quotation mark. Electron does not start when anything
 * follows an address: https://www.electronjs.org/blog/protocol-handler-fix
 */
import { safeRoute } from './shell/pages';

export const LINK_SCHEME = 'nx-finetuningapp';
const MAX_LENGTH = 4096;

export interface AppLink {
  route: string;
  /** The address of the team server whose screen it is. Null when the link does not say it. */
  server: string | null;
}

export function appLinkIn(args: readonly string[]): string | undefined {
  return args.find((argument) => argument.toLowerCase().startsWith(`${LINK_SCHEME}:`));
}

/** Null when it is not a link that the app has made. */
export function readAppLink(address: string): AppLink | null {
  if (address.length > MAX_LENGTH || !URL.canParse(address)) return null;
  const url = new URL(address);
  if (url.protocol !== `${LINK_SCHEME}:` || url.host !== 'open') return null;
  const route = url.searchParams.get('path');
  if (route === null || safeRoute(route) !== route) return null;
  const server = url.searchParams.get('server');
  if (server === null) return { route, server };
  if (!URL.canParse(server)) return null;
  const { protocol, origin } = new URL(server);
  return protocol === 'https:' ? { route, server: origin } : null;
}

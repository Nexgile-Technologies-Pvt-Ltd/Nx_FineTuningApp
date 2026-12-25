/**
 * The check on outside links.
 *
 * A link can come from a hostile document, so it opens only after this check and
 * after the user has seen the address. The address itself can carry stolen text to
 * an outside server, which is why the user is asked each time.
 */
import type { OpenLinkResult } from '../preload/contract';

const MAX_LENGTH = 2048;

export type CheckedLink =
  | { allowed: true; url: string; host: string; warnings: string[] }
  | { allowed: false; detail: string };

/** Characters that hide or reorder text on the screen, so that an address looks like another one. */
const HIDDEN = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u;

export function checkLink(address: string): CheckedLink {
  if (address.length > MAX_LENGTH) {
    return { allowed: false, detail: `The address is longer than ${MAX_LENGTH} characters.` };
  }
  if (HIDDEN.test(address)) {
    return { allowed: false, detail: 'The address has hidden characters in it.' };
  }
  let url: URL;
  try {
    url = new URL(address);
  } catch {
    return { allowed: false, detail: 'This is not a complete web address.' };
  }

  if (url.protocol === 'mailto:') {
    // Some mail programs attach files or run commands from the part after "?".
    const recipient = url.pathname;
    if (!/^[^\s@,;?&]+@[^\s@,;?&]+$/.test(decodeQuietly(recipient))) {
      return { allowed: false, detail: 'This is not a complete email address.' };
    }
    return {
      allowed: true,
      url: `mailto:${recipient}`,
      host: decodeQuietly(recipient),
      warnings: [],
    };
  }

  if (url.protocol !== 'https:' && url.protocol !== 'http:') {
    return {
      allowed: false,
      detail: `Only web and email addresses open from the app. This one starts with "${url.protocol}".`,
    };
  }
  if (url.username !== '' || url.password !== '') {
    return { allowed: false, detail: 'The address has a user name or password in it.' };
  }

  const warnings: string[] = [];
  if (url.protocol === 'http:') warnings.push('The connection to this site is not encrypted.');
  if (url.hostname.split('.').some((label) => label.startsWith('xn--'))) {
    warnings.push('The name of this site uses letters that can look like other letters.');
  }
  if (url.search.length + url.hash.length > 200) {
    warnings.push('The address is long and may carry information from your documents.');
  }
  return { allowed: true, url: url.href, host: url.host, warnings };
}

function decodeQuietly(text: string): string {
  try {
    return decodeURIComponent(text);
  } catch {
    return text;
  }
}

export interface LinkOpener {
  /** Shows the address to the user and resolves to true when they agree. */
  confirm(link: { url: string; host: string; warnings: string[] }): Promise<boolean>;
  openExternal(url: string): Promise<void>;
}

/** Opens links one at a time, so that a page cannot cover the screen with questions. */
export function createLinkHandler(
  opener: LinkOpener,
): (address: string) => Promise<OpenLinkResult> {
  let busy = false;
  return async (address) => {
    const link = checkLink(address);
    if (!link.allowed) return { opened: false, reason: 'not_allowed', detail: link.detail };
    if (busy) {
      return { opened: false, reason: 'busy', detail: 'Another link is waiting for your answer.' };
    }
    busy = true;
    try {
      if (!(await opener.confirm(link))) {
        return {
          opened: false,
          reason: 'user_declined',
          detail: 'You chose not to open this link.',
        };
      }
      await opener.openExternal(link.url);
      return { opened: true };
    } catch {
      return {
        opened: false,
        reason: 'failed',
        detail: 'The computer has no program that opens this link.',
      };
    } finally {
      busy = false;
    }
  };
}

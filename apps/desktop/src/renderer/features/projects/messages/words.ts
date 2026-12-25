/** What the screen of the messages says about channels, rules and messages. */
import type { Schemas } from '@nexgile/api-client';
import type { IconName, Tone } from '@nexgile/ui';

export type Channel = Schemas['MessageChannel'];
export type ChannelKind = Channel['kind'];
export type Rule = Schemas['MessageRule'];
export type About = Rule['about'][number];
export type Sent = Schemas['SentMessage'];

export const MESSAGES_PATH = '/projects/messages';

export const KIND: Record<ChannelKind, string> = {
  email: 'Email',
  slack: 'Slack',
  teams: 'Teams',
  webhook: 'Your own program',
};

export const ABOUT: Record<About, { label: string; hint: string }> = {
  approval: { label: 'Approvals', hint: 'Something stands still until a person decides.' },
  failure: { label: 'Failures', hint: 'A training run, an import or another job failed.' },
  drift: { label: 'Drift', hint: 'A live model got worse, or people ask it something else.' },
  budget: { label: 'Budgets', hint: 'A budget is nearly used up, or over.' },
};
export const ABOUTS = Object.keys(ABOUT) as About[];

interface Words {
  tone: Tone;
  icon?: IconName;
  words: string;
}

export function channelState(channel: Channel): Words {
  if (!channel.is_on) return { tone: 'quiet', icon: 'stateOff', words: 'Off' };
  if (channel.is_stopped) return { tone: 'bad', words: 'Stopped' };
  if (channel.failing_since) return { tone: 'warn', words: 'Not working now' };
  if (channel.last_sent_at) return { tone: 'good', words: 'Works' };
  return { tone: 'quiet', words: 'Not tried yet' };
}

/** Somebody has to know about it. */
export const isBroken = (channel: Channel) => channel.is_on && channel.failing_since !== null;

export const SENT: Record<Sent['state'], Words> = {
  waiting: { tone: 'quiet', icon: 'stateWaiting', words: 'Waiting' },
  sending: { tone: 'info', icon: 'stateRunning', words: 'On its way' },
  sent: { tone: 'good', words: 'Sent' },
  failed: { tone: 'bad', words: 'Not delivered' },
  unclear: { tone: 'warn', words: 'Nobody knows' },
  ended: { tone: 'quiet', icon: 'stateOff', words: 'Not needed any more' },
};

export function aboutWords({ about }: Rule): string {
  if (about.length === ABOUTS.length) return 'Everything';
  const words = about.map((one) => ABOUT[one].label).join(', ');
  return words.charAt(0) + words.slice(1).toLowerCase();
}

export function when(rule: Rule): string {
  if (rule.summary_at) return `One summary a day at ${rule.summary_at} (${rule.time_zone})`;
  if (rule.quiet_from && rule.quiet_until) {
    return `At once, but not from ${rule.quiet_from} to ${rule.quiet_until} (${rule.time_zone})`;
  }
  return 'At once';
}

/** The computer and the port, as the engine names them. Empty when it is no address of the web. */
export function placeOf(address: string): string {
  const found = /^(https?):\/\/(?:[^/?#@]*@)?(\[[^\]]+\]|[^:/?#[\]]+)(?::(\d+))?(?:[/?#]|$)/i.exec(
    address.trim(),
  );
  if (!found?.[1] || !found[2]) return '';
  const port = found[3] ?? (found[1].toLowerCase() === 'http' ? '80' : '443');
  return `${found[2].toLowerCase()}:${Number(port)}`;
}

export const looksLikeEmail = (text: string) =>
  /^[^\s@<>,;:"()[\]\\]+@[^\s@<>,;:"()[\]\\]+$/.test(text);

/** All time zones that this computer knows. The own one stays in the list, also under another name. */
export function timeZones(chosen: string): string[] {
  const known = Intl.supportedValuesOf('timeZone');
  return [...new Set(['UTC', chosen, ...known])].sort();
}

export const ownTimeZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

/**
 * The last filter before a line gets into the diagnostics file.
 *
 * What goes in was picked field by field already (`facts.ts`), so this finds nothing as long
 * as everybody keeps to the rules. It is for the text that somebody writes by mistake.
 */
/** Words that must not leave this computer. */
export interface PrivateWords {
  user: string;
  home: string;
  computer: string;
  /** Such as the names of the workspaces. */
  names: readonly string[];
}

const NUMBER = '(?:25[0-5]|2[0-4]\\d|1?\\d?\\d)';
/** A path can have spaces, so everything up to a quote or the end of the line belongs to it. */
const FORMS: readonly (readonly [RegExp, string])[] = [
  [/[^\s"'<>()[\],;:]+@[^\s"'<>()[\],;:]+/g, '<email>'],
  [/\bfile:\/\/[^"'<>|\r\n]*/gi, '<path>'],
  [/\b[a-z][a-z0-9+.-]*:\/\/[^\s"'<>]+/gi, '<address>'],
  [/(?:\b[a-z]:[\\/]|\\\\)[^"'<>|\r\n]*/gi, '<path>'],
  [/(?<![\w.)\]}>~-])~?\/(?=[^\s/])[^"'<>|\r\n]*/g, '<path>'],
  [new RegExp(`(?<![\\w.])(?:${NUMBER}\\.){3}${NUMBER}(?![\\w.])`, 'g'), '<address>'],
  [/(?<![\w:])(?:[0-9a-f]{1,4}[:-]){4,7}[0-9a-f]{1,4}(?![\w:])/gi, '<address>'],
  [/(?<![\w:])[0-9a-f:]*::[0-9a-f:]*(?![\w:])/gi, '<address>'],
  [/\bBearer\s+\S+/gi, '<key>'],
  [/\b(?:sk|pk|hf|gh[a-z]|github_pat|xox[a-z]|glpat|AKIA|AIza|nx)[-_]?[\w-]{12,}/g, '<key>'],
  [/(?<![\w+/=-])(?=[\w+/=-]*\d)(?=[\w+/=-]*[a-z])[\w+/=-]{32,}/gi, '<key>'],
];

const literal = (text: string): string => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Takes out only the known words. For text whose form was checked in another way. */
export function hideWords(words: PrivateWords): (text: string) => string {
  const marks = new Map<string, string>();
  for (const name of words.names) marks.set(name.trim().toLowerCase(), '<name>');
  marks.set(words.computer.trim().toLowerCase(), '<computer>');
  // A folder of a home can have another name than its user, for example `zoe.COMPANY`.
  const folder = words.home.split(/[\\/]/).findLast((part) => part !== '') ?? '';
  marks.set(folder.toLowerCase(), '<user>');
  marks.set(words.user.trim().toLowerCase(), '<user>');
  const known = [...marks.keys()].filter((word) => word.length > 1);
  if (known.length === 0) return (text) => text;
  // The longest first, so that no half of a name stays.
  known.sort((a, b) => b.length - a.length);
  const form = new RegExp(
    `(?<![\\p{L}\\p{N}])(?:${known.map(literal).join('|')})(?![\\p{L}\\p{N}])`,
    'giu',
  );
  return (text) => text.replace(form, (word) => marks.get(word.toLowerCase()) ?? '<name>');
}

/** Takes out the known words, and everything that looks like a path, an address or a key. */
export function hideAll(words: PrivateWords): (text: string) => string {
  const known = hideWords(words);
  return (text) => {
    let result = text;
    for (const [form, mark] of FORMS) result = result.replace(form, mark);
    return known(result);
  };
}

/** Does it for each text in a value. The names of fields come from our own code. */
export function hideIn(value: unknown, hide: (text: string) => string): unknown {
  if (typeof value === 'string') return hide(value);
  if (Array.isArray(value)) return value.map((item) => hideIn(item, hide));
  if (typeof value === 'object' && value !== null) {
    return Object.fromEntries(
      Object.entries(value).map(([name, item]) => [name, hideIn(item, hide)]),
    );
  }
  return value;
}

/**
 * Checks for messages that come from the window.
 *
 * The window shows text from customer documents, so every message is treated as if
 * an attacker wrote it. Unknown fields are dropped, and a wrong type is an error.
 */
export class InvalidMessage extends Error {
  constructor(where: string, expected: string) {
    super(`${where} must be ${expected}.`);
    this.name = 'InvalidMessage';
  }
}

export type Check<T> = (value: unknown, where: string) => T;

export function string(maxLength: number, options: { empty?: boolean } = {}): Check<string> {
  return (value, where) => {
    if (typeof value !== 'string' || value.length > maxLength || (!options.empty && value === '')) {
      throw new InvalidMessage(where, `a text of at most ${maxLength} characters`);
    }
    return value;
  };
}

export const boolean: Check<boolean> = (value, where) => {
  if (typeof value !== 'boolean') throw new InvalidMessage(where, 'true or false');
  return value;
};

export function wholeNumber(least: number, most: number): Check<number> {
  return (value, where) => {
    if (!Number.isInteger(value) || (value as number) < least || (value as number) > most) {
      throw new InvalidMessage(where, `a whole number from ${least} to ${most}`);
    }
    return value as number;
  };
}

export const bytes: Check<Uint8Array> = (value, where) => {
  if (!(value instanceof Uint8Array)) throw new InvalidMessage(where, 'bytes');
  return value;
};

export function oneOf<const T extends string>(...allowed: readonly T[]): Check<T> {
  return (value, where) => {
    if (!allowed.includes(value as T))
      throw new InvalidMessage(where, `one of ${allowed.join(', ')}`);
    return value as T;
  };
}

export function optional<T>(check: Check<T>): Check<T | undefined> {
  return (value, where) => (value === undefined ? undefined : check(value, where));
}

export function list<T>(check: Check<T>, maxLength: number): Check<T[]> {
  return (value, where) => {
    if (!Array.isArray(value) || value.length > maxLength) {
      throw new InvalidMessage(where, `a list of at most ${maxLength} items`);
    }
    return value.map((item, index) => check(item, `${where}[${index}]`));
  };
}

function plainObject(value: unknown, where: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new InvalidMessage(where, 'an object');
  }
  return value as Record<string, unknown>;
}

export function record<T>(check: Check<T>, maxEntries: number): Check<Record<string, T>> {
  return (value, where) => {
    const entries = Object.entries(plainObject(value, where));
    if (entries.length > maxEntries) {
      throw new InvalidMessage(where, `an object with at most ${maxEntries} fields`);
    }
    // The name of a field can come from a document, and the sentence goes to the log.
    return Object.fromEntries(entries.map(([key, item]) => [key, check(item, `${where}.*`)]));
  };
}

type Shape = Record<string, Check<unknown>>;
type Checked<S extends Shape> = { [K in keyof S]: ReturnType<S[K]> };

/** Keeps only the fields in `shape`, so nothing unexpected travels further. */
export function object<S extends Shape>(shape: S): Check<Checked<S>> {
  return (value, where) => {
    const source = plainObject(value, where);
    const result: Record<string, unknown> = {};
    for (const [key, check] of Object.entries(shape)) {
      const checked = check(
        Object.hasOwn(source, key) ? source[key] : undefined,
        `${where}.${key}`,
      );
      if (checked !== undefined) result[key] = checked;
    }
    return result as Checked<S>;
  };
}

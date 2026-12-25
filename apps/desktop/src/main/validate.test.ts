// @vitest-environment node
import { describe, expect, it } from 'vitest';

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
} from './validate';

describe('checks for messages from the window', () => {
  it('keeps only the fields it knows', () => {
    const check = object({ a: string(5), b: optional(boolean) });
    expect(check({ a: 'x', b: true, c: 'extra' }, 'message')).toEqual({ a: 'x', b: true });
    expect(check({ a: 'x' }, 'message')).toEqual({ a: 'x' });
  });

  it('does not read fields from the prototype', () => {
    const check = object({ constructor: optional(string(5)) });
    expect(Object.keys(check({}, 'message'))).toEqual([]);
  });

  it.each([
    ['a text that is too long', () => string(3)('four', 'x')],
    ['an empty text', () => string(3)('', 'x')],
    ['a number for a text', () => string(3)(1, 'x')],
    ['a word that is not in the list', () => oneOf('a', 'b')('c', 'x')],
    ['a list that is too long', () => list(boolean, 1)([true, true], 'x')],
    ['an object for a list', () => list(boolean, 1)({ length: 0 }, 'x')],
    ['a list for an object', () => object({})([], 'x')],
    ['null for an object', () => record(boolean, 1)(null, 'x')],
    ['too many fields', () => record(boolean, 1)({ a: true, b: true }, 'x')],
    ['a text for bytes', () => bytes('abc', 'x')],
  ])('refuses %s', (_name, run) => {
    expect(run).toThrow(InvalidMessage);
  });

  it('names the place of the mistake', () => {
    expect(() => object({ a: list(boolean, 3) })({ a: [true, 1] }, 'message')).toThrow(
      'message.a[1]',
    );
  });
});

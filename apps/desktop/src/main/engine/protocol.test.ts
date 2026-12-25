// @vitest-environment node
import { describe, expect, it } from 'vitest';

import { helloLine, lineReader, parseEngineLine } from './protocol';
import { cleanEngineLine } from './stderr';

describe('messages of the engine', () => {
  it('are read', () => {
    expect(parseEngineLine('{"event":"ready","protocol":1,"port":5000,"version":"1.2.3"}')).toEqual(
      {
        event: 'ready',
        protocol: 1,
        port: 5000,
        version: '1.2.3',
      },
    );
    expect(parseEngineLine('{"event":"progress","step":"Checking","done":1,"total":3}')).toEqual({
      event: 'progress',
      step: 'Checking',
      done: 1,
      total: 3,
    });
    expect(parseEngineLine('{"event":"failed","code":"x"}')).toMatchObject({
      problem: { code: 'x', detail: expect.any(String), next_step: expect.any(String) },
    });
  });

  it.each([
    '',
    'text',
    'null',
    '[1]',
    '{}',
    '{"event":"other"}',
    '{"event":"ready","port":0}',
    '{"event":"ready","port":"80"}',
  ])('are not confused with other output: %j', (line) => expect(parseEngineLine(line)).toBeNull());

  it('arrive in pieces', () => {
    const lines: string[] = [];
    const read = lineReader((line) => lines.push(line), 20);
    const text = Buffer.from('größe\r\nzwei\n' + 'x'.repeat(50) + '\ndrei\nvier');
    for (const byte of text) read(Buffer.from([byte]));
    expect(lines).toEqual(['größe', 'zwei', 'drei']);
  });

  it('start with one line that holds the token', () => {
    expect(helloLine('abc')).toBe(
      '{"protocol":1,"token":"abc","first_workspace":"ask","interrupted_jobs":"ask"}\n',
    );
  });
});

describe('what is kept from standard error', () => {
  it('is the place and the type of an error, never its text', () => {
    const lines = [
      'Traceback (most recent call last):',
      '  File "/home/zoe/Nx/engine/python/lib/python3.12/site-packages/lib/a.py", line 12, in run',
      '    prompt = "MARKER"',
      '  File "C:\\Users\\Zoe\\nx_engine\\core\\app.py", line 3, in <module>',
      '  File "/home/zoe/MARKER/script.py", line 9',
      'lib.errors.ParseError: could not read "MARKER"',
      'KeyError',
      'some log line with MARKER',
    ];
    const kept = lines.map(cleanEngineLine).filter((line) => line !== null);
    expect(kept).toEqual([
      'Traceback',
      '  lib/a.py:12 in run',
      '  nx_engine/core/app.py:3 in <module>',
      '  script.py:9',
      '  lib.errors.ParseError',
      '  KeyError',
    ]);
  });
});

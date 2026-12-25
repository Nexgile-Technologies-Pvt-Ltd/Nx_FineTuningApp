// @vitest-environment node
import { describe, expect, it } from 'vitest';

import { helloLine, lineReader, parseEngineLine } from './protocol';
import { engineLineCleaner, isCleanEngineLine } from './stderr';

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
  const keep = (lines: string[]): string[] =>
    lines.map(engineLineCleaner()).filter((line) => line !== null);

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
    const kept = keep(lines);
    expect(kept).toEqual([
      'Traceback',
      '  lib/a.py:12 in run',
      '  nx_engine/core/app.py:3 in <module>',
      '  code outside of the app',
      '  lib.errors.ParseError',
    ]);
    expect(kept.every(isCleanEngineLine)).toBe(true);
  });

  it('has nothing of a message with several lines, whatever they look like', () => {
    const kept = keep([
      'Traceback (most recent call last):',
      '  File "/opt/python/lib/python3.12/json/decoder.py", line 355, in raw_decode',
      '    raise JSONDecodeError("Expecting value", s, err.value)',
      'json.decoder.JSONDecodeError: Expecting value: line 1',
      'MARKER: a line of the document',
      'MARKERError',
      '  File MARKER',
      '',
      'During handling of the above exception, another exception occurred:',
      '',
      '  + Exception Group Traceback (most recent call last):',
      '  |   File "D:\\Programme\\Nx\\engine\\python\\Lib\\asyncio\\taskgroups.py", line 145, in __aexit__',
      '  |     raise me from None',
      '  | ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)',
      '  +-+---------------- 1 ----------------',
      '    | MARKERError: the text of a prompt',
    ]);
    expect(kept).toEqual([
      'Traceback',
      '  json/decoder.py:355 in raw_decode',
      '  json.decoder.JSONDecodeError',
      'Traceback',
      '  asyncio/taskgroups.py:145 in __aexit__',
      '  ExceptionGroup',
    ]);
    expect(kept.every(isCleanEngineLine)).toBe(true);
  });

  it('is the level and the writer of a log line, from a warning up', () => {
    const kept = keep([
      '2026-12-25 12:00:00,123 INFO nx_engine.core.api: MARKER',
      '2026-12-25 12:00:00,123 WARNING nx_engine.modules.sources.sync: MARKER',
      '2026-12-25 12:00:00,123 ERROR nx_engine: MARKER',
      'MARKERError: the second line of it',
      '2026-12-25 12:00:00,123 WARNING nx_engine.core.job_runner: the job 0193-ab (training.run) failed with OutOfMemoryError at run.py:12 in start > <string>:3 in <lambda>',
      '2026-12-25 12:00:00,123 WARNING nx_engine.core.job_runner: The process of the job 0193-ab (training.run) ended with code -9',
      '2026-12-25 12:00:00,123 WARNING nx_engine.core.job_runner: the job 0193-ab (training.run) failed with MARKER text at x',
    ]);
    const runner = 'WARNING nx_engine.core.job_runner';
    expect(kept).toEqual([
      'WARNING nx_engine.modules.sources.sync',
      'ERROR nx_engine',
      `${runner}: training.run failed with OutOfMemoryError at run.py:12 in start > <string>:3 in <lambda>`,
      `${runner}: training.run ended with code -9`,
      runner,
    ]);
    expect(kept.every(isCleanEngineLine)).toBe(true);
  });
});

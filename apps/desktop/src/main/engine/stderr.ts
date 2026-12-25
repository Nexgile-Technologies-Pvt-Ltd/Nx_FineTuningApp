/**
 * What the app keeps from the engine's standard error.
 *
 * An error message of a library can hold a piece of a document or a prompt. So only the shape
 * of a Python traceback is kept, which is the file, the line and the type of the error. Of a
 * log line, only its level and the part of the engine that wrote it are kept. Two sentences
 * about failed jobs are kept as well, because they are made of code only.
 */
const TRACEBACK = /^[\s|+]*(?:Exception Group )?Traceback \(most recent call last\):$/;
const FRAME = /^[\s|]*File "(.+)", line (\d+)(?:, in ([\w<>.]+))?$/;
/** `lib.errors.ParseError: could not read …`. In a group of errors, `|` stands before it. */
const ERROR = /^(?:\s*\| )?([A-Za-z_][\w.<>]*)(?::|$)/;
const LOG_LINE = /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} (WARNING|ERROR|CRITICAL) ([\w.]+): (.*)$/;
/** From `engine/nx_engine/core/job_runner.py`. The kind of the job, and how it ended. */
const JOB_LINES = [
  /^the job [\w-]+ \(([\w.]+)\) (failed with [\w.]+ at [\w.<>-]+:\d+ in [\w<>.]+(?: > [\w.<>-]+:\d+ in [\w<>.]+)*)$/,
  /^The process of the job [\w-]+ \(([\w.]+)\) (ended with code (?:-?\d+|None))$/,
];

/** Our own packages, whose names stay in the path. */
const OURS = /^nx_(?:engine|trainer|mlx)$/;
/** Folders that hold code and never a file of the user. `Lib` is Python itself on Windows. */
const ROOTS = [/^site-packages$/, OURS, /^python3\.\d+$/, /^Lib$/];

/** The part of a path that names code, or null. The part before it can hold the user's name. */
function codePath(file: string): string | null {
  if (/^<frozen [\w.]+>$/.test(file)) return file;
  const parts = file.split(/[\\/]/);
  for (const root of ROOTS) {
    const at = parts.findLastIndex((part) => root.test(part));
    if (at === -1 || at === parts.length - 1) continue;
    return parts.slice(root === OURS ? at : at + 1).join('/');
  }
  return null;
}

/**
 * Reads the lines in their order, and gives what is safe to keep of each one, or null.
 *
 * A message can have several lines, and one of them can look like the type of an error. So a
 * type counts only as the first thing after the last place of a traceback.
 */
export function engineLineCleaner(): (line: string) => string | null {
  let afterPlace = false;
  return (line) => {
    if (TRACEBACK.test(line)) {
      afterPlace = false;
      return 'Traceback';
    }
    const frame = FRAME.exec(line);
    if (frame) {
      afterPlace = true;
      const place = codePath(frame[1] ?? '');
      if (place === null) return '  code outside of the app';
      return `  ${place}:${frame[2]}${frame[3] ? ` in ${frame[3]}` : ''}`;
    }
    const entry = LOG_LINE.exec(line);
    if (entry) {
      afterPlace = false;
      const [, level, writer, text = ''] = entry;
      const job = JOB_LINES.map((form) => form.exec(text)).find((found) => found !== null);
      return `${level} ${writer}${job ? `: ${job[1]} ${job[2]}` : ''}`;
    }
    const error = afterPlace ? ERROR.exec(line) : null;
    if (!error) return null;
    afterPlace = false;
    return `  ${error[1]}`;
  };
}

const KEPT = [
  /^Traceback$/,
  /^ {2}code outside of the app$/,
  /^ {2}(?:<frozen [\w.]+>|[\w./<>-]+):\d+(?: in [\w<>.]+)?$/,
  /^ {2}[A-Za-z_][\w.<>]*$/,
  /^(?:WARNING|ERROR|CRITICAL) [\w.]+$/,
  /^(?:WARNING|ERROR|CRITICAL) [\w.]+: [\w.]+ (?:failed with [\w.]+ at [\w.<>-]+:\d+ in [\w.<>: -]+|ended with code (?:-?\d+|None))$/,
];

/** Whether this has the form of what the cleaner gives. */
export const isCleanEngineLine = (text: string): boolean => KEPT.some((form) => form.test(text));

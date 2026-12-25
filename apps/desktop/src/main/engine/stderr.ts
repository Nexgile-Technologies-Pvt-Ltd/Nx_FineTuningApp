/**
 * What the app keeps from the engine's standard error.
 *
 * An error message of a library can hold a piece of a document or a prompt, so only the
 * shape of a Python traceback is kept: the file, the line and the type of the error.
 */
const FRAME = /^\s*File "(.+)", line (\d+)(?:, in ([\w<>.]+))?$/;
const ERROR_TYPE = /^\s*([A-Za-z_][\w.]*(?:Error|Exception|Warning|Exit|Interrupt|Failure))(?::|$)/;

/** The part of a path that names code. The part before it can hold the user's name. */
function codePath(file: string): string {
  const parts = file.split(/[\\/]/);
  for (const root of ['site-packages', 'nx_engine']) {
    const at = parts.lastIndexOf(root);
    if (at !== -1) return parts.slice(root === 'nx_engine' ? at : at + 1).join('/');
  }
  return parts.at(-1) ?? '?';
}

/** Null when nothing of the line is safe to keep. */
export function cleanEngineLine(line: string): string | null {
  if (/^Traceback \(most recent call last\):$/.test(line)) return 'Traceback';
  const frame = FRAME.exec(line);
  if (frame) return `  ${codePath(frame[1] ?? '')}:${frame[2]}${frame[3] ? ` in ${frame[3]}` : ''}`;
  const error = ERROR_TYPE.exec(line);
  return error ? `  ${error[1]}` : null;
}

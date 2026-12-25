/**
 * The Python package of `sdk/` as one file that `pip` installs without a network. A wheel is a ZIP file
 * with a list of its files: https://packaging.python.org/en/latest/specifications/binary-distribution-format/
 */
import { type ZipEntry, zipOf } from './zip';

const PLACE = '../../../../../../sdk/';
const sources = import.meta.glob<string>('../../../../../../sdk/nx_finetuning/*.{py,typed}', {
  query: '?raw',
  import: 'default',
});

export interface Wheel {
  name: string;
  entries: ZipEntry[];
}

export async function saveablePackage(): Promise<{ name: string; content: Blob }> {
  const { name, entries } = await wheel();
  return { name, content: zipOf(entries) };
}

export async function wheel(): Promise<Wheel> {
  const files = await Promise.all(
    Object.entries(sources)
      .sort(([one], [other]) => (one < other ? -1 : 1))
      .map(async ([path, read]) => ({ name: path.slice(PLACE.length), text: await read() })),
  );
  const about = files.find((file) => file.name.endsWith('/_version.py'))?.text ?? '';
  const version = /^__version__ = "([\d.]+)"$/m.exec(about)?.[1];
  if (!version) throw new Error('The version of the Python package is missing.');
  const place = `nx_finetuning-${version}.dist-info`;
  const lines = (...text: string[]) => `${text.join('\n')}\n`;
  const entries = [
    ...files,
    {
      name: `${place}/METADATA`,
      text: lines(
        'Metadata-Version: 2.4',
        'Name: nx-finetuning',
        `Version: ${version}`,
        'Summary: Python package and command line tool for Nx FineTuningApp',
        'Requires-Python: >=3.10',
        'Requires-Dist: keyring>=25 ; extra == "keyring"',
        `Requires-Dist: mcp>=2.4.1,<3 ; python_version >= '3.11' and extra == "mcp"`,
        'Provides-Extra: keyring',
        'Provides-Extra: mcp',
      ),
    },
    {
      name: `${place}/WHEEL`,
      text: lines(
        'Wheel-Version: 1.0',
        'Generator: nx-finetuningapp',
        'Root-Is-Purelib: true',
        'Tag: py3-none-any',
      ),
    },
    {
      name: `${place}/entry_points.txt`,
      text: lines('[console_scripts]', 'nxft = nx_finetuning.cli:main'),
    },
  ];
  const list = await Promise.all(entries.map(recordOf));
  const record = `${place}/RECORD`;
  entries.push({ name: record, text: lines(...list, `${record},,`) });
  return { name: `nx_finetuning-${version}-py3-none-any.whl`, entries };
}

export async function recordOf({ name, text }: ZipEntry): Promise<string> {
  const data = new TextEncoder().encode(text);
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', data));
  const written = btoa(String.fromCharCode(...digest));
  const inAddresses = written.replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
  return `${name},sha256=${inAddresses},${data.length}`;
}

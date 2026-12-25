/** Starts the made-up company of `company.py`, and steers it. */
import { type ChildProcess, spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

export type Fate =
  'read' | 'same_file' | 'same_text' | 'near_copy' | 'other_number' | 'same_meaning' | 'damaged';

export interface CompanyFile {
  path: string;
  fate: Fate;
  guide: { title: string; department: string; other_department: string | null } | null;
  /** The path of the file that this one is a copy of. */
  original: string | null;
  has_pages: boolean;
  needs_reader: boolean;
  is_scan: boolean;
  /** The planted address of a person stands in it. */
  has_address: boolean;
  /** Each sentence that a question can be made of, and the page where it stands. */
  facts: Array<{ text: string; page: number }>;
}

export interface Report {
  /** How often each file was downloaded. */
  downloads: Record<string, number>;
  /** How often the app asked for the list of changes. */
  changes: number;
  is_down: boolean;
  /** What the app did at Microsoft's addresses, such as "GET graph.microsoft.com". */
  methods: string[];
  /** Questions to the model, by kind. */
  asked: Record<string, number>;
  /** Questions that held the planted personal address. */
  leaked: number;
}

export interface Company {
  /** The proxy, the model server and the steering all listen here. */
  address: string;
  certificate: string;
  tenant: string;
  client_id: string;
  secret: string;
  site: string;
  secret_address: string;
  files: CompanyFile[];
  report(): Promise<Report>;
  /** The line breaks after so many more downloads. */
  dropAfter(downloads: number): Promise<void>;
  restore(): Promise<void>;
  /** Somebody saves a new version of one document. */
  changeDocument(): Promise<{ path: string; before: string; after: string }>;
  stop(): void;
}

export async function startCompany(): Promise<Company> {
  const folder = mkdtempSync(path.join(tmpdir(), 'nx-company-'));
  const python = process.env.NX_PYTHON;
  if (!python) throw new Error('Start the scenarios with tests/acceptance/run.py.');
  const program: ChildProcess = spawn(
    python,
    [fileURLToPath(new URL('./company.py', import.meta.url)), folder],
    { stdio: ['pipe', 'pipe', 'inherit'] },
  );
  const facts = await new Promise<Omit<Company, 'report'>>((done, fail) => {
    program.once('exit', () => fail(new Error('The made-up company did not start.')));
    if (program.stdout) {
      createInterface({ input: program.stdout }).once('line', (line) => done(JSON.parse(line)));
    }
  });
  return withSteer(facts, () => {
    program.stdin?.end();
    program.kill();
    rmSync(folder, { recursive: true, force: true });
  });
}

function withSteer(facts: Omit<Company, 'report'>, stop: () => void): Company {
  const steer = async (body: object) => {
    const answer = await fetch(`${facts.address}/control`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
    return answer.json();
  };
  return {
    ...facts,
    report: async () => (await fetch(`${facts.address}/control`)).json(),
    dropAfter: (downloads) => steer({ drop_after: downloads }),
    restore: () => steer({ restore: true }),
    changeDocument: () => steer({ change_document: true }),
    stop,
  };
}

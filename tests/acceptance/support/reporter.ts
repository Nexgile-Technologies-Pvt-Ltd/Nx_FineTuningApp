/**
 * Writes `.nx/acceptance/<scenario>.json` and `.md`: what passed, on which system and
 * hardware, what was played by a stand-in, and what was not run and why.
 */
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { NOTE, STAND_IN } from './evidence';
import type { FullResult, Reporter, TestCase, TestResult } from './playwright.mjs';

const ROOT = fileURLToPath(new URL('../../..', import.meta.url));

type Outcome = 'passed' | 'passed with stand-ins' | 'failed' | 'not run';

interface Entry {
  test: string;
  outcome: Outcome;
  seconds: number;
  reason?: string;
  standIns: string[];
  notes: string[];
}

export default class AcceptanceReporter implements Reporter {
  private readonly entries = new Map<string, Entry>();

  onTestEnd(test: TestCase, result: TestResult): void {
    const of = (type: string) =>
      [...test.annotations, ...result.annotations]
        .filter((a) => a.type === type && a.description)
        .map((a) => a.description as string);
    const standIns = [...new Set(of(STAND_IN))];
    const reason = result.status === 'skipped' ? of('skip')[0] : firstLine(result.error?.message);
    this.entries.set(test.id, {
      test: test.titlePath().slice(3).join(' > '),
      outcome: outcomeOf(result.status, standIns.length > 0),
      seconds: Math.round(result.duration / 100) / 10,
      ...(reason ? { reason } : {}),
      standIns,
      notes: [...new Set(of(NOTE))],
    });
  }

  onEnd(result: FullResult): void {
    const scenario = process.env.NX_SCENARIO ?? 'all';
    const report = {
      scenario,
      result: result.status,
      at: new Date().toISOString(),
      app: process.env.NX_E2E_WINDOW === '1' ? 'desktop window' : 'browser',
      commit: output('git', ['rev-parse', '--short', 'HEAD']) ?? 'unknown',
      system: systemOf(),
      tests: [...this.entries.values()],
    };
    const folder = path.join(ROOT, '.nx', 'acceptance');
    mkdirSync(folder, { recursive: true });
    writeFileSync(path.join(folder, `${scenario}.json`), `${JSON.stringify(report, null, 2)}\n`);
    writeFileSync(path.join(folder, `${scenario}.md`), markdown(report));
    process.stdout.write(`\n${markdown(report)}\nWritten to .nx/acceptance/${scenario}.md\n`);
  }
}

function outcomeOf(status: TestResult['status'], standIns: boolean): Outcome {
  if (status === 'skipped') return 'not run';
  if (status !== 'passed') return 'failed';
  return standIns ? 'passed with stand-ins' : 'passed';
}

function systemOf(): Record<string, string> {
  return {
    system: `${nameOfSystem()} (${os.platform()} ${os.release()}, ${os.arch()})`,
    processor: `${os.cpus()[0]?.model.trim() ?? 'unknown'}, ${os.cpus().length} cores`,
    memory: `${Math.round(os.totalmem() / 2 ** 30)} GB`,
    gpu: gpuOf(),
  };
}

function nameOfSystem(): string {
  if (os.platform() === 'darwin') return `macOS ${output('sw_vers', ['-productVersion'])}`;
  if (os.platform() === 'win32') return os.version();
  try {
    return /^PRETTY_NAME="?(.+?)"?$/m.exec(readFileSync('/etc/os-release', 'utf8'))?.[1] ?? 'Linux';
  } catch {
    return 'Linux';
  }
}

/** The name of the GPU. "none found" is an answer too: a result without a GPU says little about speed. */
function gpuOf(): string {
  if (os.platform() === 'darwin') return `${os.cpus()[0]?.model.trim()} (built in)`;
  const listed = output('nvidia-smi', ['--query-gpu=name,memory.total', '--format=csv,noheader']);
  return listed?.split('\n').join('; ') || 'none found';
}

function output(command: string, args: string[]): string | undefined {
  try {
    return execFileSync(command, args, { cwd: ROOT, stdio: ['ignore', 'pipe', 'ignore'] })
      .toString()
      .trim();
  } catch {
    return undefined;
  }
}

/** Without the colours of the terminal. */
function firstLine(text: string | undefined): string | undefined {
  const plain = text?.replaceAll(new RegExp(`${String.fromCharCode(27)}\\[[0-9;]*m`, 'g'), '');
  return plain?.split('\n')[0];
}

interface Report {
  scenario: string;
  at: string;
  app: string;
  commit: string;
  system: Record<string, string>;
  tests: Entry[];
}

function markdown(report: Report): string {
  const cell = (text: string) => text.replaceAll('|', '\\|');
  const rows = report.tests.map((entry) => {
    const remarks = [
      entry.reason,
      ...entry.standIns.map((text) => `Stand-in for ${text}`),
      ...entry.notes,
    ].filter((text) => text !== undefined);
    return `| ${cell(entry.test)} | ${entry.outcome} | ${entry.seconds} s | ${cell(remarks.join('. '))} |`;
  });
  return [
    `### ${report.scenario}`,
    '',
    `${report.at}, commit ${report.commit}, in the ${report.app}.`,
    '',
    ...Object.entries(report.system).map(([name, value]) => `- ${name}: ${value}`),
    '',
    '| Test | Result | Time | Remarks |',
    '| --- | --- | --- | --- |',
    ...rows,
    '',
  ].join('\n');
}

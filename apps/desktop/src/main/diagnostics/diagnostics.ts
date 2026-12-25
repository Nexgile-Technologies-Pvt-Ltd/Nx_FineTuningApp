/**
 * Collects the facts for support, shows each line, and saves what the user leaves in (#42).
 *
 * The main process does this alone, so it works when the engine does not start and when the
 * screens are broken. The file holds exactly the lines that were shown.
 */
import { writeFile } from 'node:fs/promises';

import type {
  DiagnosticsDraft,
  DiagnosticsSaved,
  DiagnosticsSection,
} from '../../preload/contract';
import { diskProblem, saveWhole } from '../save-file';
import { code, engineFacts, type EngineFacts, type FactClient } from './facts';
import { hideAll, hideIn, hideWords, type PrivateWords } from './hide';
import { recentLog, type RecentLog } from './logs';
import { zip } from './zip';

/** Lines that the window gets at once. */
export const PAGE = 500;

/** The codes of what did not work, as the parts of the app know them. */
export interface ProblemCodes {
  engine: string | null;
  update: string | null;
  backup: string | null;
}

export interface DiagnosticsParts {
  client: FactClient;
  logFile: string;
  privateWords(): Omit<PrivateWords, 'names'>;
  app(): object;
  computer(): Promise<object>;
  settings(): object;
  problems(): Promise<ProblemCodes>;
  /** Asks where to save it. Null when the user cancels. */
  choosePlace(suggestedName: string): Promise<string | null>;
  note(text: string): void;
}

type Section = Omit<DiagnosticsSection, 'lines'> & { lines: string[] };

export class Diagnostics {
  private at = new Date();
  private sections: Section[] = [];

  constructor(private readonly parts: DiagnosticsParts) {}

  async collect(): Promise<DiagnosticsDraft> {
    const at = new Date();
    const [engine, computer, problems] = await Promise.all([
      engineFacts(this.parts.client),
      this.parts.computer(),
      this.parts.problems(),
    ]);
    const words = { ...this.parts.privateWords(), names: engine.workspaceNames };
    const hide = { hideAll: hideAll(words), hideWords: hideWords(words) };
    const log = await recentLog(this.parts.logFile, hide);
    const json = (value: unknown): string[] =>
      JSON.stringify(hideIn(value, hide.hideAll), null, 2).split('\n');

    this.at = at;
    this.sections = [
      {
        name: 'app',
        title: 'App',
        about: 'The version of the app and how it runs.',
        file: 'app.json',
        lines: json({ collected_at: at.toISOString(), ...this.parts.app() }),
      },
      {
        name: 'computer',
        title: 'Computer',
        about: 'The system, the processor, the memory, the disk and the screens.',
        file: 'computer.json',
        lines: json(computer),
      },
      {
        name: 'hardware',
        title: 'Hardware check',
        about: 'What the app found out about the graphics cards, and what works on this computer.',
        file: 'hardware.json',
        lines: json(engine.hardware),
      },
      {
        name: 'settings',
        title: 'Settings',
        about:
          'The settings of the app. An address or a folder is not shown, only whether it is set.',
        file: 'settings.json',
        lines: json({ ...this.parts.settings(), network: engine.network }),
      },
      {
        name: 'engine',
        title: 'Engine',
        about: 'The parts that are running, the space that they use, and the add-on packs.',
        file: 'engine.json',
        lines: json(engine.engine),
      },
      {
        name: 'jobs',
        title: 'Jobs',
        about: 'The kind, the state and the times of the newest 200 jobs. No titles and no names.',
        file: 'jobs.json',
        lines: oneLineEach(hideIn(engine.jobs, hide.hideWords)),
      },
      {
        name: 'errors',
        title: 'Errors',
        about:
          'The codes and types of errors, and how often each one is in the jobs and in the log.',
        file: 'errors.json',
        lines: json(errors(problems, engine, log)),
      },
      {
        name: 'log',
        title: 'Log',
        about:
          'What the app did, the oldest line first. Of an error, only its type and its place in our code.',
        file: 'log.txt',
        lines: [...aboutLog(log), ...log.lines],
      },
    ];
    return {
      sections: this.sections.map((section) => ({ ...section, lines: section.lines.length })),
      page: PAGE,
    };
  }

  /** At most `PAGE` lines of a section, from this one on. */
  lines(name: string, from: number): string[] {
    return this.sections.find((one) => one.name === name)?.lines.slice(from, from + PAGE) ?? [];
  }

  /** Saves only these sections. */
  async save(names: readonly string[]): Promise<DiagnosticsSaved> {
    const chosen = this.sections.filter(({ name }) => names.includes(name));
    const day = this.at.toISOString().slice(0, 16).replace(/[T:]/g, '-');
    const target = await this.parts.choosePlace(`diagnostics-${day}.zip`);
    if (target === null) return { saved: false, problem: null };
    try {
      const bytes = await zip(
        chosen.map(({ file, lines }) => ({ name: file, content: `${lines.join('\n')}\n` })),
        this.at,
      );
      await saveWhole(target, (partial) => writeFile(partial, bytes, { flag: 'wx' }));
    } catch (error) {
      return { saved: false, problem: diskProblem(error) };
    }
    this.parts.note('A diagnostics file was saved.');
    return { saved: true, problem: null };
  }

  /** The window is closed, so nobody needs the lines any more. */
  forget(): void {
    this.sections = [];
  }
}

/** One item in one line is easier to read than one field in one line. */
function oneLineEach(value: unknown): string[] {
  if (!Array.isArray(value)) return JSON.stringify(value, null, 2).split('\n');
  if (value.length === 0) return ['[]'];
  const last = value.length - 1;
  return [
    '[',
    ...value.map((item, index) => `  ${JSON.stringify(item)}${index === last ? '' : ','}`),
    ']',
  ];
}

const mib = (bytes: number): string => (bytes / 1024 / 1024).toFixed(1);

function aboutLog({ size, tooOld, unknown }: RecentLog): string[] {
  const lines: string[] = [];
  if (tooOld > 0) {
    lines.push(
      `(The log has ${mib(size)} MiB. The oldest ${mib(tooOld)} MiB are not in this file.)`,
    );
  }
  if (unknown > 0) {
    lines.push(
      `(${unknown} ${unknown === 1 ? 'line does' : 'lines do'} not have the form of our log, and ${unknown === 1 ? 'is' : 'are'} not in this file.)`,
    );
  }
  return lines;
}

function count(values: Iterable<string>): Record<string, number> {
  const counts = new Map<string, number>();
  for (const value of values) counts.set(value, (counts.get(value) ?? 0) + 1);
  return Object.fromEntries(counts);
}

function errors(problems: ProblemCodes, engine: EngineFacts, log: RecentLog): object {
  const jobs = Array.isArray(engine.jobs) ? engine.jobs : [];
  const inLog = function* () {
    for (const line of log.lines) {
      const type = / engine(?: {3}| .* failed with )([A-Za-z_][\w.<>]*)(?:$| at )/.exec(line);
      if (type?.[1]) yield type[1];
    }
  };
  return {
    engine: code(problems.engine),
    workspace: engine.workspaceProblem,
    update: code(problems.update),
    backup: code(problems.backup),
    jobs: count(jobs.map((job) => job.code).filter((one) => one !== null)),
    in_the_log: count(inLog()),
  };
}

/** A team server for a test: a real engine with a real sign-in, see `team_server.py`. */
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import path from 'node:path';
import { createInterface } from 'node:readline';

import { appFolder, python } from './app';

export class TeamServer {
  private constructor(
    private readonly process: ChildProcessWithoutNullStreams,
    private readonly lines: AsyncIterator<string>,
    readonly address: string,
    /** Of the company, for the settings of the app. */
    readonly certificateFile: string,
  ) {}

  static async start(...options: string[]): Promise<TeamServer> {
    const program = path.join(appFolder, 'src/main/e2e/team_server.py');
    const child = spawn(python, ['-X', 'utf8', program, ...options]);
    child.stderr.pipe(process.stderr);
    const lines = createInterface(child.stdout)[Symbol.asyncIterator]();
    const { value } = await lines.next();
    if (typeof value !== 'string') throw new Error('The team server did not start.');
    const said = JSON.parse(value) as { address: string; certificate_file: string };
    return new TeamServer(child, lines, said.address, said.certificate_file);
  }

  async order(line: string): Promise<string> {
    this.process.stdin.write(`${line}\n`);
    const { value } = await this.lines.next();
    return JSON.parse(value as string) as string;
  }

  async stop(): Promise<void> {
    const ended = new Promise((resolve) => this.process.once('exit', resolve));
    this.process.stdin.end();
    await ended;
  }
}

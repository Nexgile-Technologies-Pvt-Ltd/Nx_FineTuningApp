/** The way to a server on this computer, which a test can cut like a cable. */
import { createServer, connect, type AddressInfo, type Server, type Socket } from 'node:net';

export class Cable {
  /** How many bytes came through from the server. */
  bytes = 0;
  /** How often a program has connected. */
  connections = 0;
  private limit = Number.POSITIVE_INFINITY;
  private readonly sockets = new Set<Socket>();
  private onCut = (): void => {};

  private constructor(
    private readonly server: Server,
    readonly port: number,
  ) {}

  static async to(port: number): Promise<Cable> {
    let cable: Cable | null = null;
    const server = createServer((from) => cable?.through(from, connect(port, '127.0.0.1')));
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    cable = new Cable(server, (server.address() as AddressInfo).port);
    return cable;
  }

  /** Cuts the cable after so many more bytes. Resolves when that has happened. */
  cutAfter(bytes: number): Promise<void> {
    this.limit = this.bytes + bytes;
    return new Promise((resolve) => {
      this.onCut = resolve;
    });
  }

  async mend(): Promise<void> {
    await new Promise<void>((resolve) => this.server.listen(this.port, '127.0.0.1', resolve));
  }

  private cut(): void {
    this.limit = Number.POSITIVE_INFINITY;
    this.server.close();
    for (const socket of this.sockets) socket.destroy();
    this.onCut();
  }

  private through(from: Socket, to: Socket): void {
    this.connections += 1;
    for (const [one, other] of [
      [from, to],
      [to, from],
    ] as const) {
      this.sockets.add(one);
      one.on('error', () => other.destroy());
      one.on('close', () => {
        this.sockets.delete(one);
        other.destroy();
      });
    }
    from.pipe(to);
    to.on('data', (part: Buffer) => {
      if (this.bytes + part.length > this.limit) return this.cut();
      this.bytes += part.length;
      // The other side takes it slower than it comes.
      if (!from.write(part)) to.pause();
    });
    from.on('drain', () => to.resume());
  }
}

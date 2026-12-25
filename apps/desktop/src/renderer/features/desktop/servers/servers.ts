/** What the screens about team servers ask the app. */
import type { Answered, NxBridge, ServersState, TeamServer } from '../../../../preload/contract';
import { partOf, useLive } from '../live';

export type Servers = NxBridge['servers'];

export const servers = (): Servers | null => partOf('servers');

export const useServers = (): ServersState | null => useLive(servers);

/** The server on which the user works, or null on this computer. */
export const currentOf = (state: ServersState | null): TeamServer | null =>
  state?.servers.find((one) => one.id === state.current) ?? null;

/** For a form: the problem belongs above its buttons. */
export async function resultOf<T>(answer: Promise<Answered<T>> | undefined): Promise<T> {
  const found = await answer;
  if (!found) throw new Error('Team servers need the app.');
  if (found.problem) throw found.problem;
  return found.value;
}

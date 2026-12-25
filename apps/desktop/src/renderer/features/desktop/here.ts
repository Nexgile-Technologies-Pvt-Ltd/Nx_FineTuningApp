/**
 * The engine on this computer, also while the user works on a team server: `engine.GET("/api/v1/...")`.
 * The screens of the app itself use it, for example for the list of the workspaces.
 */
import { ON_THIS_COMPUTER } from '../../../preload/contract';
import { engine as where } from '../../app/engine';

type Call = (path: string, init?: { headers?: object }) => unknown;

const here = (call: unknown): Call => {
  const ask = call as Call;
  return (path, init) =>
    ask(path, { ...init, headers: { ...init?.headers, [ON_THIS_COMPUTER]: '1' } });
};

export const engine = {
  ...where,
  GET: here(where.GET),
  POST: here(where.POST),
  PUT: here(where.PUT),
  PATCH: here(where.PATCH),
  DELETE: here(where.DELETE),
} as typeof where;

/**
 * What whoever is signed in may do. The engine checks every request by itself. A screen uses this only
 * to leave out what the engine would refuse. In the desktop app the user may do everything.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { useRequest } from '@nexgile/ui';
import { useCallback } from 'react';
import { engine } from '../../app/engine';

export type Right = Schemas['Right'];

/** `null` as the project stands for what all projects share. */
export type Can = (right: Right, projectId: string | null) => boolean;

export interface Me {
  can: Can;
  /** False in the desktop app, which has one user and no login. */
  peopleSignIn: boolean;
  /** Also true for a team server that has one token for all. */
  onTeamServer: boolean;
}

export function useMe(): Me {
  const state = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/my-rights', { signal })),
    [],
  );
  const mine = state.status === 'ready' ? state.data : null;
  const unknown = state.status === 'error' || state.status === 'stopped';
  const can = useCallback<Can>(
    (right, projectId) => {
      // When nobody knows, the button stays, and the engine says why it refuses.
      if (!mine) return unknown;
      if (mine.everywhere.includes(right)) return true;
      const here = mine.projects.find((one) => one.project_id === projectId);
      return here?.rights.includes(right) ?? false;
    },
    [mine, unknown],
  );
  return {
    can,
    peopleSignIn: mine?.people_sign_in ?? false,
    onTeamServer: mine?.on_team_server ?? false,
  };
}

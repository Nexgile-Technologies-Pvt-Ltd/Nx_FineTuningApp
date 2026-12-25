/**
 * What the person who is signed in may do. The engine checks every request by itself. The screens use
 * this only to leave out what the engine would refuse. In the desktop app the one user may do everything.
 */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { type Loadable, useRequest } from '@nexgile/ui';
import { createContext, type ReactNode, useCallback, useContext } from 'react';
import { engine } from './engine';
import { useLiveReload } from './live';

/** One line of the table in `docs/roles.md`. */
export type Right = Schemas['Right'];
type Answer = Schemas['MyRights'];
export type MyRights = Pick<Answer, 'everywhere' | 'projects'> &
  Partial<Pick<Answer, 'people_sign_in'>>;

/** `null` as the project stands for what all projects share, such as prices. */
export type Can = (right: Right, projectId: string | null) => boolean;

/** Null when nobody knows. Then everything stays, and the engine says why it refuses. */
const RightsContext = createContext<MyRights | null>(null);

/** Tests of a screen use it to look at the screen as somebody else: `<RightsProvider mine={…}>`. */
export function RightsProvider(props: { mine: MyRights | null; children: ReactNode }) {
  return <RightsContext value={props.mine}>{props.children}</RightsContext>;
}

/**
 *     const can = useRights();
 *     {can('build', projectId) && <Button>New dataset</Button>}
 *     {can('manage', null) && <Button>Change the price</Button>}
 */
export function useRights(): Can {
  const mine = useContext(RightsContext);
  return useCallback<Can>(
    (right, projectId) => {
      if (!mine || mine.everywhere.includes(right)) return true;
      const here = mine.projects.find((one) => one.project_id === projectId);
      return here?.rights.includes(right) ?? false;
    },
    [mine],
  );
}

/** For what stands on every screen, such as the menu: is there any project with this right? */
export function useRightSomewhere(): (right: Right) => boolean {
  const mine = useContext(RightsContext);
  return useCallback(
    (right) =>
      !mine ||
      mine.everywhere.includes(right) ||
      mine.projects.some((one) => one.rights.includes(right)),
    [mine],
  );
}

/** False in the desktop app, which has one user and no login. */
export function usePeopleSignIn(): boolean {
  return useContext(RightsContext)?.people_sign_in ?? false;
}

/** Asks the engine once for the whole app, and again when the list of projects changes. */
export function useMyRights(): Loadable<MyRights> {
  const mine = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/security/my-rights', { signal })),
    [],
  );
  useLiveReload(['projects.changed'], mine.reload);
  return mine;
}

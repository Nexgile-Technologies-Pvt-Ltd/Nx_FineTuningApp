/** The head that the screens of this module share. */
import { PageHeader, Tabs } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';
import type { Me } from './rights';

const TABS = [
  { id: '/security', label: 'Activity log', needs: 'look' },
  { id: '/security/connections', label: 'Outgoing connections', needs: 'look' },
  { id: '/security/secrets', label: 'Passwords and keys', needs: 'manage' },
  { id: '/security/console', label: 'Health', needs: 'manage' },
  { id: '/security/sign-in', label: 'Sign-in', needs: 'manage' },
] as const;

export type Place = (typeof TABS)[number]['id'];

export function SecurityFrame(props: {
  active: Place;
  me: Me;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  // The log shows each person the entries of their projects. The others are about all projects.
  const { can, peopleSignIn } = props.me;
  const tabs = TABS.filter(
    (tab) =>
      tab.id === props.active ||
      (can(tab.needs, null) && (tab.id !== '/security/sign-in' || peopleSignIn)),
  );
  return (
    <div className="nx-stack">
      <PageHeader title="Security" actions={props.actions}>
        What happened in this workspace, what leaves this computer, which passwords the app keeps,
        and how its parts are.
      </PageHeader>
      <Tabs label="Parts of Security" tabs={tabs} active={props.active} onChange={navigate}>
        <div className="nx-stack">{props.children}</div>
      </Tabs>
    </div>
  );
}

/** The head that the screens of this module share. */
import { PageHeader, Tabs } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';
import type { Me } from './rights';

const TABS = [
  { id: '/security', label: 'Activity log', needs: 'look' },
  { id: '/security/connections', label: 'Outgoing connections', needs: 'look' },
  { id: '/security/secrets', label: 'Passwords and keys', needs: 'manage' },
  { id: '/security/protection', label: 'Keys and regions', needs: 'manage' },
  { id: '/security/log-export', label: 'Log export', needs: 'manage' },
  { id: '/security/time-limits', label: 'Time limits', needs: 'manage' },
  { id: '/security/console', label: 'Health', needs: 'manage' },
  { id: '/security/sign-in', label: 'Sign-in', needs: 'manage' },
  { id: '/security/people', label: 'People and roles', needs: 'manage' },
  // Everybody sees those for which they answer.
  { id: '/security/service-accounts', label: 'Service accounts', needs: null },
  // Everybody can use a code, whatever their roles are.
  { id: '/security/emergency', label: 'Emergency access', needs: null },
] as const;

/** There is no login in the desktop app, so there are no people either. */
const ONLY_WITH_LOGIN: readonly string[] = [
  '/security/sign-in',
  '/security/people',
  '/security/service-accounts',
  '/security/emergency',
];

/** On a computer of one person, the key and the place of the data are that computer. */
const ONLY_ON_A_SERVER: readonly string[] = ['/security/protection'];

export type Place = (typeof TABS)[number]['id'];

export function SecurityFrame(props: {
  active: Place;
  me: Me;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  // The log shows each person the entries of their projects. The others are about all projects.
  const { can, peopleSignIn, onTeamServer } = props.me;
  const tabs = TABS.filter(
    (tab) =>
      tab.id === props.active ||
      ((tab.needs === null || can(tab.needs, null)) &&
        (peopleSignIn || !ONLY_WITH_LOGIN.includes(tab.id)) &&
        (onTeamServer || !ONLY_ON_A_SERVER.includes(tab.id))),
  );
  return (
    <div className="nx-stack">
      <PageHeader title="Security" actions={props.actions}>
        What happened in this workspace, what leaves this computer, which passwords the app keeps,
        how long data stays, and how its parts are.
      </PageHeader>
      <Tabs label="Parts of Security" tabs={tabs} active={props.active} onChange={navigate}>
        <div className="nx-stack">{props.children}</div>
      </Tabs>
    </div>
  );
}

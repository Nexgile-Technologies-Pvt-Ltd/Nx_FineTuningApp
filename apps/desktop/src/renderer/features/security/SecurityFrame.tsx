/** The head that the screens of this module share. */
import { PageHeader, Tabs } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';
import type { Can } from './rights';

const TABS = [
  { id: '/security', label: 'Activity log', needs: 'look' },
  { id: '/security/connections', label: 'Outgoing connections', needs: 'look' },
  { id: '/security/secrets', label: 'Passwords and keys', needs: 'manage' },
  { id: '/security/console', label: 'Health', needs: 'manage' },
] as const;

export type Place = (typeof TABS)[number]['id'];

export function SecurityFrame(props: {
  active: Place;
  can: Can;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  // The log shows each person the entries of their projects. The others are about all projects.
  const tabs = TABS.filter((tab) => tab.id === props.active || props.can(tab.needs, null));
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

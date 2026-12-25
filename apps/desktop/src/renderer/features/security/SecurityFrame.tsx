/** The head that the three screens of this module share. */
import { PageHeader, Tabs } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';

const TABS = [
  { id: '/security', label: 'Activity log' },
  { id: '/security/connections', label: 'Outgoing connections' },
  { id: '/security/secrets', label: 'Passwords and keys' },
] as const;

export type Place = (typeof TABS)[number]['id'];

export function SecurityFrame(props: { active: Place; actions?: ReactNode; children: ReactNode }) {
  const navigate = useNavigate();
  return (
    <div className="nx-stack">
      <PageHeader title="Security" actions={props.actions}>
        What happened in this workspace, what leaves this computer, and which passwords the app
        keeps.
      </PageHeader>
      <Tabs label="Parts of Security" tabs={TABS} active={props.active} onChange={navigate}>
        <div className="nx-stack">{props.children}</div>
      </Tabs>
    </div>
  );
}

/** The head that the screens of this module share. */
import { PageHeader, Tabs } from '@nexgile/ui';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';

const TABS = [
  { id: '/api', label: 'Access' },
  { id: '/api/agents', label: 'Agents' },
  { id: '/api/tuning', label: 'Tuning jobs' },
  { id: '/api/guide', label: 'Guide' },
  { id: '/api/reference', label: 'Reference' },
] as const;

export function ApiFrame(props: {
  active: (typeof TABS)[number]['id'];
  actions?: ReactNode;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  return (
    <div className="nx-stack">
      <PageHeader title="API for scripts" actions={props.actions}>
        Your own scripts on this computer can do what you do on the screens, with the same rules and
        the same activity log.
      </PageHeader>
      <Tabs
        label="Parts of the API"
        tabs={TABS}
        active={props.active}
        onChange={(place) => navigate(place)}
      >
        <div className="nx-stack">{props.children}</div>
      </Tabs>
    </div>
  );
}

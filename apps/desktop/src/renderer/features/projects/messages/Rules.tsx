/** All rules: what goes to whom, through which channel, and when. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  StatusLabel,
  useCursorRows,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { useOpenProject } from '../../../app/projects';
import { RuleForm } from './RuleForm';
import { aboutWords, type Channel, type Rule, when } from './words';

export function Rules(props: { channels: Channel[]; round: number; onChanged: () => void }) {
  const { channels, round, onChanged } = props;
  const { projects } = useOpenProject();
  const [editing, setEditing] = useState<Rule | 'new' | null>(null);
  const [deleting, setDeleting] = useState<Rule | null>(null);
  const rows = useCursorRows<Rule>(
    async ({ cursor, limit, signal }) => {
      const page = await unwrap(
        engine.GET('/api/v1/projects/messages/rules', {
          params: { query: { limit, ...(cursor ? { cursor } : {}) } },
          signal,
        }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [round],
  );
  const known = projects?.status === 'ready' ? projects.data : [];
  const channelOf = (rule: Rule) => channels.find((one) => one.id === rule.channel_id);
  const columns: Array<Column<Rule>> = [
    {
      id: 'about',
      header: 'Tells about',
      cell: aboutWords,
      minWidth: 13,
      grow: 2,
    },
    {
      id: 'project',
      header: 'Project',
      cell: (rule) => (
        <bdi>
          {rule.project_id === null
            ? 'Every project'
            : (known.find((one) => one.id === rule.project_id)?.name ?? 'A project')}
        </bdi>
      ),
      minWidth: 10,
      grow: 2,
    },
    {
      id: 'to',
      header: 'Goes to',
      cell: (rule) => (
        <bdi>
          {rule.person_name ? `${rule.person_name}, ` : ''}
          {channelOf(rule)?.name}
        </bdi>
      ),
      minWidth: 12,
      grow: 2,
    },
    { id: 'when', header: 'When', cell: when, minWidth: 13, grow: 2 },
    {
      id: 'state',
      header: 'State',
      cell: (rule) =>
        rule.is_on ? (
          <StatusLabel tone="good">In use</StatusLabel>
        ) : (
          <StatusLabel tone="quiet" icon="stateOff">
            Off
          </StatusLabel>
        ),
      minWidth: 6,
    },
  ];
  const add = (
    <Button icon="add" onClick={() => setEditing('new')}>
      Add a rule
    </Button>
  );
  const close = () => setEditing(null);
  const rule = editing === 'new' ? null : editing;

  return (
    <Card title="Rules" actions={add}>
      <p>What the app tells, to whom, and when. Open a rule to change it.</p>
      <DataTable
        label="Rules"
        columns={columns}
        rows={rows}
        rowId={(one) => one.id}
        onOpenRow={setEditing}
        maxHeight="24rem"
        whenEmpty={
          <EmptyState title="No rule yet">
            A channel alone sends nothing. A rule says which events go there. It covers what happens
            from then on.
          </EmptyState>
        }
      />
      <Dialog
        open={editing !== null}
        title={rule ? 'Change the rule' : 'Add a rule'}
        onClose={close}
      >
        <div className="nx-stack">
          <RuleForm
            rule={rule}
            channels={channels}
            onSaved={() => {
              close();
              onChanged();
            }}
            onCancel={close}
          />
          {rule && (
            <div>
              <Button
                variant="quiet"
                icon="trash"
                onClick={() => {
                  close();
                  setDeleting(rule);
                }}
              >
                Delete this rule
              </Button>
            </div>
          )}
        </div>
      </Dialog>
      {deleting && (
        <ConfirmDialog
          open
          danger
          title="Delete this rule?"
          confirmLabel="Delete the rule"
          onConfirm={async () => {
            await unwrap(
              engine.DELETE('/api/v1/projects/messages/rules/{rule_id}', {
                params: { path: { rule_id: deleting.id } },
              }),
            );
            onChanged();
          }}
          onClose={() => setDeleting(null)}
        >
          <p>What still waits because of it is not sent. The channel stays.</p>
        </ConfirmDialog>
      )}
    </Card>
  );
}

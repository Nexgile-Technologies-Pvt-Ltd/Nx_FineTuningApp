import {
  Button,
  Card,
  Dialog,
  ErrorState,
  Form,
  formatDateTime,
  Load,
  Notice,
  plural,
  RadioField,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useRights } from '../../app/rights';
import { type Case, changeSide, loadCase, type Side } from './requests';
import { useAssign } from './useAssign';
import { SIDES, SideLabel } from './words';

/** What the conversation of a trace may be used for, and who said so. */
export function SideCard({ caseId, projectId }: { caseId: string; projectId: string }) {
  const state = useRequest((signal) => loadCase(caseId, signal), [caseId]);
  const can = useRights();
  const [changing, setChanging] = useState(false);
  const assign = useAssign(projectId, () => ({ case_ids: [caseId] }), state.reload);
  const mayBuild = can('build', projectId);
  return (
    <Card title="What it is for">
      <Load state={state} loadingLabel="Loading what it is for">
        {(it) => (
          <div className="nx-stack">
            <p>
              <SideLabel side={it.side} /> {inWords(it)}
            </p>
            {it.copies > 0 && (
              <p className="nx-hint">
                {plural(it.copies, 'other conversation asks', 'other conversations ask')} nearly the
                same, and always {it.copies === 1 ? 'has' : 'have'} the same use.
              </p>
            )}
            {assign.problem && <ErrorState problem={assign.problem} compact />}
            {assign.said && <Notice tone="good" title={assign.said} />}
            {mayBuild && it.side === 'free' && (
              <div className="traces-buttons">{assign.buttons()}</div>
            )}
            {mayBuild && it.side !== 'free' && it.can_change && (
              <div className="traces-buttons">
                <Button onClick={() => setChanging(true)}>Change the use</Button>
              </div>
            )}
            <Dialog
              open={changing}
              title="Change what it is for"
              size="small"
              onClose={() => setChanging(false)}
            >
              <ChangeForm
                it={it}
                projectId={projectId}
                onDone={() => {
                  setChanging(false);
                  state.reload();
                }}
                onCancel={() => setChanging(false)}
              />
            </Dialog>
          </div>
        )}
      </Load>
    </Card>
  );
}

function inWords(it: Case): string {
  if (it.side === 'free') return 'Nobody has chosen a use for this conversation yet.';
  if (it.side === 'kept_out') {
    return 'It resembles a conversation for training and one for testing, so it is used for neither.';
  }
  if (it.used_at && it.used_by) {
    return `It went into “${it.used_by}” on ${formatDateTime(it.used_at)}. The use can no longer change.`;
  }
  if (!it.can_change) return 'A near copy of it is in use, so this can no longer change.';
  return it.side_by && it.side_at
    ? `${it.side_by} chose this on ${formatDateTime(it.side_at)}. It is not in use yet.`
    : 'It follows a near copy. It is not in use yet.';
}

type Other = Exclude<Side, 'kept_out'>;

function ChangeForm(props: {
  it: Case;
  projectId: string;
  onDone: () => void;
  onCancel: () => void;
}) {
  const { it, projectId, onDone, onCancel } = props;
  const others = (['training', 'testing', 'free'] as const).filter((side) => side !== it.side);
  const form = useForm<{ side: Other; reason: string }>({
    initial: { side: others[0] ?? 'free', reason: '' },
    validate: ({ reason }) => ({ reason: reason.trim() ? null : 'Say why, for the activity log.' }),
    onSubmit: async ({ side, reason }) => {
      await changeSide(it.id, { project_id: projectId, side, reason: reason.trim() });
      onDone();
    },
  });
  return (
    <Form form={form} submitLabel="Change the use" onCancel={onCancel}>
      <RadioField<Other>
        label="New use"
        {...form.field('side')}
        options={others.map((value) => ({ value, label: SIDES[value] }))}
      />
      <TextField label="Reason" maxLength={200} {...form.field('reason')} />
    </Form>
  );
}

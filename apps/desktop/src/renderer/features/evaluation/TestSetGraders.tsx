/** The graders of a test set. A change makes a new version of the set. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  EmptyState,
  ErrorState,
  KeyValueList,
  Load,
  Notice,
  type Problem,
  RadioField,
  TextField,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { type GraderKind, type GraderRule, RULE_WORDS, type VersionInfo } from './data';
import { type DraftGrader, finishGrader, GraderFields, newGrader } from './GraderFields';
import { useGraderKinds } from './GradersScreen';
import { GraderTrial } from './GraderTrial';

interface Props {
  info: VersionInfo;
  onChanged: () => void;
}

export function TestSetGraders(props: Props) {
  const kinds = useGraderKinds(props.info.test_set.line_id);
  return (
    <Load state={kinds} loadingLabel="Loading the graders">
      {(data) => <Graders {...props} kinds={data.items} />}
    </Load>
  );
}

function Graders({ info, onChanged, kinds }: Props & { kinds: readonly GraderKind[] }) {
  const [draft, setDraft] = useState<DraftGrader[] | null>(null);
  const [rule, setRule] = useState<GraderRule>(info.grader_rule);
  const [reason, setReason] = useState('');
  const [wrong, setWrong] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const labelOf = (kind: string) => kinds.find((entry) => entry.kind === kind)?.label ?? kind;
  const stored = info.graders.map((grader) => ({
    id: grader.id,
    kind: grader.kind,
    name: grader.name ?? '',
    settings: (grader.settings ?? {}) as DraftGrader['settings'],
  }));
  const graders = draft ?? stored;
  const nameOf = (id: string) => {
    const found = graders.find((grader) => grader.id === id);
    return found ? found.name || labelOf(found.kind) : id;
  };

  async function save() {
    if (!reason.trim()) {
      setWrong('Say in a few words why you make this change.');
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/evaluation/test-sets/{test_set_id}/versions', {
          params: { path: { test_set_id: info.test_set.id } },
          body: {
            base_version: info.test_set.version,
            reason,
            graders: graders.map((grader) => finishGrader(grader, kinds)),
            grader_rule: rule,
            put_in_use: true,
            drop_blind: false,
            clear_system_prompt: false,
          },
        }),
      );
      setDraft(null);
      setReason('');
      onChanged();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  if (draft === null) {
    return (
      <div className="nx-stack">
        {graders.length > 1 && <p>{RULE_WORDS[info.grader_rule]}.</p>}
        {graders.map((grader) => (
          <Card key={grader.id} title={nameOf(grader.id)}>
            <KeyValueList
              items={[
                { label: 'Kind', value: labelOf(grader.kind) },
                ...(kinds.find((kind) => kind.kind === grader.kind)?.settings ?? []).map(
                  (setting) => ({
                    label: setting.label,
                    value: showSetting(grader.settings[setting.name] ?? setting.default ?? null),
                  }),
                ),
              ]}
            />
            {kinds.find((kind) => kind.kind === grader.kind)?.newer_kind && (
              <Notice tone="info" title="A newer version of this grader is there.">
                Change the graders to use it. Results from before stay with this version.
              </Notice>
            )}
          </Card>
        ))}
        <div>
          <Button
            icon="edit"
            blockedReason={info.in_use ? null : 'Go to the version in use to change its graders.'}
            onClick={() => setDraft(stored)}
          >
            Change the graders
          </Button>
        </div>
        <p className="nx-hint">
          Is your rule not among them?{' '}
          <Link to={`/evaluation/lines/${info.test_set.line_id}/graders`}>
            Add a grader of your own
          </Link>
        </p>
        <h2>Try them</h2>
        <GraderTrial
          graders={graders.map((grader) => finishGrader(grader, kinds))}
          rule={info.grader_rule}
          lineId={info.test_set.line_id}
          nameOf={nameOf}
        />
      </div>
    );
  }
  return (
    <div className="nx-stack">
      {draft.length === 0 && (
        <EmptyState title="No grader">A test set needs at least one.</EmptyState>
      )}
      {draft.map((grader, index) => (
        <Card
          key={grader.id}
          title={nameOf(grader.id)}
          actions={
            <Button
              size="small"
              icon="trash"
              onClick={() => setDraft(draft.filter((entry) => entry.id !== grader.id))}
            >
              Remove
            </Button>
          }
        >
          <TextField
            label="Name"
            optional
            maxLength={200}
            value={grader.name}
            onChange={(name) => setDraft(draft.with(index, { ...grader, name }))}
          />
          <GraderFields
            kinds={kinds}
            value={grader}
            onChange={(next) => setDraft(draft.with(index, next))}
          />
        </Card>
      ))}
      <div>
        <Button icon="add" onClick={() => setDraft([...draft, newGrader('exact', draft)])}>
          Add a grader
        </Button>
      </div>
      {draft.length > 1 && (
        <RadioField<GraderRule>
          label="When graders disagree"
          value={rule}
          onChange={setRule}
          options={(Object.keys(RULE_WORDS) as GraderRule[]).map((value) => ({
            value,
            label: RULE_WORDS[value],
          }))}
        />
      )}
      <TextField
        label="Reason for the change"
        value={reason}
        error={wrong}
        maxLength={2000}
        onChange={(text) => {
          setReason(text);
          setWrong(null);
        }}
      />
      {problem && <ErrorState problem={problem} compact />}
      <div className="nx-row">
        <Button onClick={() => setDraft(null)}>Cancel</Button>
        <Button
          variant="primary"
          busy={busy}
          blockedReason={draft.length ? null : 'Add at least one grader.'}
          onClick={() => void save()}
        >
          Save as a new version
        </Button>
      </div>
    </div>
  );
}

function showSetting(value: string | number | boolean | null): string {
  if (value === null || value === '') return 'Not set';
  if (typeof value === 'boolean') return value ? 'On' : 'Off';
  return String(value);
}

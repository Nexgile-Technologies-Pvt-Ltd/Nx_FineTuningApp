/** The rules that decide about a release of a model line, with every older version (EVL-7). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  formatDateTime,
  KeyValueList,
  Load,
  PageHeader,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import type { TestSet } from './data';
import { ReleaseRulesDialog } from './ReleaseRulesDialog';
import { policyLines, type PolicyVersion, type ReleaseRules } from './release-words';

/** What nobody can turn off, because without it a pass would mean nothing. */
const ALWAYS = [
  'No case on the critical list may fail.',
  'The version is not worse than the live one. Without a live version this does not apply.',
  'It is as safe as the model was before tuning, and each safety group reaches its floor.',
  'Every AI judge that graded the answers was compared with people.',
  'What was not measured counts as not passed. So does a result from too few cases.',
];

export function ReleaseRulesScreen({ params }: ScreenProps) {
  const line = params['lineId'] ?? '';
  const [changing, setChanging] = useState(false);
  const path = { params: { path: { line_id: line } } };
  const found = useRequest(
    async (signal) => {
      const [rules, sets] = await Promise.all([
        unwrap(engine.GET('/api/v1/evaluation/lines/{line_id}/release-rules', { ...path, signal })),
        unwrap(
          engine.GET('/api/v1/evaluation/test-sets', {
            params: { query: { line_id: line } },
            signal,
          }),
        ),
      ]);
      return { rules, sets: sets.items.map((entry) => entry.test_set) };
    },
    [line],
  );
  return (
    <div className="nx-stack">
      <PageHeader
        title="Rules for a release"
        trail={<Link to={`/evaluation?line=${line}`}>Test sets</Link>}
        actions={
          <Button
            variant="primary"
            blockedReason={found.status === 'ready' ? null : 'The rules are not loaded yet.'}
            onClick={() => setChanging(true)}
          >
            Change the rules
          </Button>
        }
      >
        A version of this model line can answer real users only when it passes all of them.
      </PageHeader>
      <Load state={found} loadingLabel="Loading the rules">
        {({ rules, sets }) => (
          <>
            <Rules rules={rules} sets={sets} />
            <ReleaseRulesDialog
              open={changing}
              rules={rules}
              sets={sets}
              onClose={() => setChanging(false)}
              onSaved={() => {
                setChanging(false);
                if (found.status === 'ready') found.reload();
              }}
            />
          </>
        )}
      </Load>
    </div>
  );
}

function Rules({ rules, sets }: { rules: ReleaseRules; sets: readonly TestSet[] }) {
  const { current, test_set: testSet, safety_set: safetySet, general_set: generalSet } = rules;
  const nameOf = (id: string) =>
    sets.find((set) => set.id === id)?.name ?? 'A test set that is gone';
  const lines = policyLines(current.policy, nameOf);
  return (
    <>
      <Card title={`In use: version ${current.number}`}>
        <KeyValueList items={lines} />
        <p className="nx-hint">
          {testSet ? (
            <>
              Now “<span dir="auto">{testSet.name}</span>”, version {testSet.version}, decides.
            </>
          ) : (
            'This model line has no test set yet, so no version can pass.'
          )}{' '}
          {!safetySet && 'It has no safety cases yet, so no version can pass. '}
          {!generalSet &&
            current.policy.general !== 'off' &&
            'It has no tests of general skills yet. '}
        </p>
      </Card>
      <Card title="These rules always apply">
        <ul>
          {ALWAYS.map((rule) => (
            <li key={rule}>{rule}</li>
          ))}
        </ul>
      </Card>
      <h2>Versions</h2>
      <DataTable
        label="Versions of the rules"
        layout="fit"
        columns={columns(rules.versions, nameOf)}
        rows={rules.versions}
        rowId={(row) => String(row.number)}
      />
    </>
  );
}

function columns(
  versions: readonly PolicyVersion[],
  nameOf: (id: string) => string,
): ReadonlyArray<Column<PolicyVersion>> {
  const changes = (version: PolicyVersion): string[] => {
    const before = versions.find((other) => other.number === version.number - 1);
    if (!before) return [];
    const old = policyLines(before.policy, nameOf);
    return policyLines(version.policy, nameOf)
      .map((line, index) => ({ ...line, was: old[index]?.value ?? '' }))
      .filter((line) => line.value !== line.was)
      .map((line) => `${line.label}: ${line.was} → ${line.value}`);
  };
  return [
    {
      id: 'number',
      header: 'Version',
      minWidth: 5,
      grow: 0,
      align: 'end',
      cell: (row) => row.number,
    },
    {
      id: 'when',
      header: 'Since',
      minWidth: 11,
      cell: (row) => (row.created_at ? formatDateTime(row.created_at) : 'The start'),
    },
    {
      id: 'reason',
      header: 'Reason',
      minWidth: 14,
      grow: 2,
      cell: (row) => <span dir="auto">{row.reason}</span>,
    },
    {
      id: 'changes',
      header: 'What changed',
      minWidth: 18,
      grow: 3,
      cell: (row) =>
        changes(row).map((change) => (
          <div key={change} dir="auto">
            {change}
          </div>
        )),
    },
  ];
}

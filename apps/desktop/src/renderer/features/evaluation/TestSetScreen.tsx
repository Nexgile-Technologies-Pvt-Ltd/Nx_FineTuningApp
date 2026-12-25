/** One test set: its cases, its graders, its versions and its blind part. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  ErrorState,
  formatDateTime,
  Load,
  Notice,
  PageHeader,
  type Problem,
  plural,
  Tabs,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { BlindTab } from './BlindTab';
import { CasesTab } from './CasesTab';
import { blindWords, saveText, type VersionInfo } from './data';
import { HarmfulTexts } from './HarmfulTexts';
import { JudgesTab } from './JudgesTab';
import { NewRunDialog } from './NewRunDialog';
import { NotesTab } from './NotesTab';
import { RunList } from './RunList';
import { TestSetGraders } from './TestSetGraders';
import { VersionsTab } from './VersionsTab';

const TABS = ['cases', 'runs', 'notes', 'graders', 'judges', 'versions', 'blind'] as const;
type TabId = (typeof TABS)[number];

export function TestSetScreen({ params, query }: ScreenProps) {
  const id = params['id'] ?? '';
  const wanted = Number(query.get('version')) || undefined;
  const info = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}', {
          params: { path: { test_set_id: id }, query: wanted ? { version: wanted } : {} },
          signal,
        }),
      ),
    [id, wanted],
  );
  return (
    <Load state={info} loadingLabel="Loading the test set">
      {(data) => <TestSetView info={data} onChanged={info.status === 'ready' ? info.reload : NO} />}
    </Load>
  );
}

const NO = () => undefined;

function TestSetView({ info, onChanged }: { info: VersionInfo; onChanged: () => void }) {
  const [query, setQuery] = useSearchParams();
  const tab = TABS.find((id) => id === query.get('tab')) ?? 'cases';
  const [problem, setProblem] = useState<Problem | null>(null);
  const [starting, setStarting] = useState(false);
  const navigate = useNavigate();
  const set = info.test_set;

  async function save() {
    setProblem(null);
    try {
      const text = await unwrap(
        engine.GET('/api/v1/evaluation/test-sets/{test_set_id}/export', {
          params: { path: { test_set_id: set.id }, query: { version: set.version } },
          parseAs: 'text',
        }),
      );
      saveText(`${set.name} v${set.version}.jsonl`, String(text));
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <>
      <PageHeader
        title={set.name}
        trail={<Link to={`/evaluation?line=${set.line_id}`}>Test sets</Link>}
        actions={
          <>
            <Button icon="download" onClick={() => void save()}>
              Save as a file
            </Button>
            <Button variant="primary" onClick={() => setStarting(true)}>
              Start a run
            </Button>
          </>
        }
      >
        Version {set.version} of {formatDateTime(set.created_at)},{' '}
        {plural(set.open_cases, 'open case', 'open cases')}. {blindWords(set)}.
      </PageHeader>
      {problem && <ErrorState problem={problem} compact />}
      {!info.in_use && (
        <Notice tone="info" title="This version is not in use.">
          The gate counts only results with the version that is in use.
        </Notice>
      )}
      {info.corrected_cases > 0 && (
        <Notice
          tone="warn"
          title={`${plural(info.corrected_cases, 'case', 'cases')} of this version turned out to be wrong.`}
        >
          Results with this version may be too low or too high. A later version has the correction.
        </Notice>
      )}
      {(info.overlapping_cases ?? 0) > 0 && (
        <Notice
          tone="warn"
          title={`${plural(info.overlapping_cases ?? 0, 'case is', 'cases are')} also in the training data.`}
        >
          A model can pass those by heart. Replace them, or take them out of the training data.
        </Notice>
      )}
      <Tabs<TabId>
        label="Parts of the test set"
        active={tab}
        onChange={(id) =>
          setQuery(
            (old) => {
              old.set('tab', id);
              return old;
            },
            { replace: true },
          )
        }
        tabs={[
          { id: 'cases', label: 'Cases', note: String(set.open_cases) },
          { id: 'runs', label: 'Runs' },
          { id: 'notes', label: 'Notes' },
          { id: 'graders', label: 'Graders', note: String(info.graders.length) },
          { id: 'judges', label: 'Labels and judges' },
          { id: 'versions', label: 'Versions' },
          { id: 'blind', label: 'Blind part', note: String(set.blind_cases) },
        ]}
      >
        {tab === 'cases' && (
          <HarmfulTexts when={set.kind === 'safety'}>
            <CasesTab info={info} onChanged={onChanged} />
          </HarmfulTexts>
        )}
        {tab === 'runs' && <RunList lineId={set.line_id} testSetId={set.id} />}
        {tab === 'notes' && <NotesTab testSetId={set.id} />}
        {tab === 'graders' && <TestSetGraders info={info} onChanged={onChanged} />}
        {tab === 'judges' && <JudgesTab info={info} />}
        {tab === 'versions' && <VersionsTab info={info} onChanged={onChanged} />}
        {tab === 'blind' && <BlindTab info={info} onChanged={onChanged} />}
      </Tabs>
      <NewRunDialog
        open={starting}
        info={info}
        onClose={() => setStarting(false)}
        onStarted={(runId) => navigate(`/evaluation/runs/${runId}`)}
      />
    </>
  );
}

import {
  Button,
  Card,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  type Problem,
  Progress,
  SelectField,
  Tabs,
  toProblem,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { type ReactNode, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { useRights } from '../../app/rights';
import { FailureTable } from './FailureTable';
import { FilterBar } from './FilterBar';
import {
  countAgain,
  type Failure,
  type FailureOverview,
  type FollowUp,
  type Grouping,
  loadFailureOverview,
  loadFailures,
  loadGroupings,
  loadThemes,
  type Reason,
  startGrouping,
  stopGrouping,
  type Themes,
} from './failures';
import { filterOf, inWords, withFilter } from './filter';
import { type Names, useNames } from './names';
import { address, NoProject, projectOf } from './project';
import type { Filter } from './requests';
import { ThemeList } from './ThemeList';
import { REASONS } from './themeWords';
import { useReloadWhile } from './useReloadWhile';
import './traces.css';

type Shown = 'themes' | 'list';

/** What goes wrong most often, so that the owner can choose what to fix. */
export function ThemesScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  return projectId ? <WhatGoesWrong projectId={projectId} /> : <NoProject />;
}

function WhatGoesWrong({ projectId }: { projectId: string }) {
  const [query, setQuery] = useSearchParams();
  const names = useNames(projectId);
  const all = useRequest((signal) => loadFailureOverview(projectId, {}, signal), [projectId]);
  const groupings = useRequest((signal) => loadGroupings(projectId, signal), [projectId]);
  const change = (values: Record<string, string>) =>
    setQuery(
      (now) => {
        const next = new URLSearchParams(now);
        for (const [key, value] of Object.entries(values)) next.set(key, value);
        return next;
      },
      { replace: true },
    );
  const started = (grouping: Grouping) => {
    groupings.reload();
    change({ grouping: grouping.id, show: 'themes' });
  };
  const list = <Failures projectId={projectId} names={names} onStarted={started} />;
  return (
    <div className="nx-stack">
      <PageHeader
        title="What goes wrong"
        trail={<Link to={address('', projectId)}>Agent traces</Link>}
        actions={<Link to={address('/doubts', projectId)}>Doubts about graders</Link>}
      >
        Answers that people or graders found bad, answers that were cut off, and requests without an
        answer. The app groups them by what people asked. The themes are suggestions, not facts.
      </PageHeader>
      <Load state={all} loadingLabel="Counting the failures">
        {(overview) => (
          <Load state={groupings} loadingLabel="Loading the themes">
            {(found) => {
              if (found.length === 0 && overview.total < overview.least) {
                return (
                  <>
                    <TooFew overview={overview} />
                    {list}
                  </>
                );
              }
              const shown: Shown = query.get('show') === 'list' ? 'list' : 'themes';
              return (
                <Tabs<Shown>
                  label="What goes wrong"
                  active={shown}
                  onChange={(show) => change({ show })}
                  tabs={[
                    { id: 'themes', label: 'Themes' },
                    { id: 'list', label: 'All failures', note: formatNumber(overview.total) },
                  ]}
                >
                  {shown === 'list' ? (
                    list
                  ) : (
                    <ThemesOf
                      projectId={projectId}
                      groupings={found}
                      chosen={query.get('grouping')}
                      overview={overview}
                      names={names}
                      onChoose={(grouping) => change({ grouping })}
                      onStarted={started}
                    />
                  )}
                </Tabs>
              );
            }}
          </Load>
        )}
      </Load>
    </div>
  );
}

function TooFew({ overview }: { overview: FailureOverview }) {
  if (overview.total === 0) return null;
  return (
    <Notice
      tone="info"
      title={`Themes need at least ${formatNumber(overview.least)} failures, and there ${
        overview.total === 1 ? 'is 1' : `are ${formatNumber(overview.total)}`
      }`}
    >
      With so few, a theme would be chance. Read them in the list.
    </Notice>
  );
}

/** Runs one call at a time, and keeps what went wrong. */
function useStart<Result>(onDone: (result: Result) => void) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function run(call: () => Promise<Result>) {
    setBusy(true);
    setProblem(null);
    try {
      onDone(await call());
    } catch (error) {
      setProblem(toProblem(error));
    }
    setBusy(false);
  }
  return { busy, problem, run };
}

// The list

function Failures(props: {
  projectId: string;
  names: Names;
  onStarted: (grouping: Grouping) => void;
}) {
  const { projectId, names, onStarted } = props;
  const can = useRights();
  const [query, setQuery] = useSearchParams();
  const filter = filterOf(query);
  const [reason, setReason] = useState<Reason | ''>('');
  const key = withFilter(new URLSearchParams(), filter).toString();
  const overview = useRequest(
    (signal) => loadFailureOverview(projectId, filter, signal),
    [projectId, key],
  );
  const rows = useCursorRows<Failure>(
    (at) => loadFailures(projectId, filter, reason || null, at),
    [projectId, key, reason],
  );
  const start = useStart(onStarted);
  const counts = overview.status === 'ready' ? overview.data : null;
  return (
    <div className="nx-stack">
      <FilterBar
        short
        filter={filter}
        onChange={(next: Filter) => setQuery((now) => withFilter(now, next), { replace: true })}
        agents={names.list}
        choices={names.choices}
      />
      <div className="traces-choice">
        <SelectField
          label="Why"
          value={reason}
          onChange={(value) => setReason(value as Reason | '')}
          options={[
            { value: '', label: counts ? `All (${formatNumber(counts.total)})` : 'All' },
            ...(Object.keys(REASONS) as Reason[]).map((it) => ({
              value: it,
              label: counts
                ? `${REASONS[it]} (${formatNumber(counts.by_reason[it] ?? 0)})`
                : REASONS[it],
            })),
          ]}
        />
        {counts && counts.total >= counts.least && can('build', projectId) && (
          <Button
            busy={start.busy}
            onClick={() => void start.run(() => startGrouping(projectId, filter))}
          >
            {`Group ${counts.total > counts.most ? 'the newest ' : ''}${formatNumber(
              Math.min(counts.total, counts.most),
            )} failures into themes`}
          </Button>
        )}
      </div>
      {start.problem && <ErrorState problem={start.problem} compact />}
      <FailureTable label="Failures" projectId={projectId} rows={rows} />
    </div>
  );
}

// The themes

function ThemesOf(props: {
  projectId: string;
  groupings: readonly Grouping[];
  chosen: string | null;
  overview: FailureOverview;
  names: Names;
  onChoose: (groupingId: string) => void;
  onStarted: (grouping: Grouping) => void;
}) {
  const { projectId, groupings, chosen, overview, names, onChoose, onStarted } = props;
  const can = useRights();
  const start = useStart(onStarted);
  const shown = groupings.find((it) => it.id === chosen) ?? groupings[0];
  if (!shown) {
    return (
      <>
        <EmptyState
          title={`${plural(overview.total, 'failure', 'failures')} in no theme yet`}
          action={
            can('build', projectId) && (
              <Button
                variant="primary"
                busy={start.busy}
                onClick={() => void start.run(() => startGrouping(projectId, {}))}
              >
                Group them into themes
              </Button>
            )
          }
        >
          The app compares the questions with a small model on your own computers. No text leaves
          them.
        </EmptyState>
        {start.problem && <ErrorState problem={start.problem} compact />}
      </>
    );
  }
  return (
    <div className="nx-stack">
      <div className="traces-choice">
        <SelectField
          label="Made"
          value={shown.id}
          onChange={onChoose}
          options={groupings.map((it) => ({
            value: it.id,
            label: `${formatDateTime(it.made_at)}, ${plural(it.failures, 'failure', 'failures')}`,
          }))}
        />
        {can('build', projectId) && (
          <Button
            busy={start.busy}
            onClick={() => void start.run(() => startGrouping(projectId, shown.filter))}
          >
            Group again
          </Button>
        )}
      </div>
      {start.problem && <ErrorState problem={start.problem} compact />}
      <OneGrouping
        key={shown.id}
        groupingId={shown.id}
        projectId={projectId}
        from={inWords(shown.filter, names)}
        mayBuild={can('build', projectId)}
      />
    </div>
  );
}

function OneGrouping(props: {
  groupingId: string;
  projectId: string;
  from: string;
  mayBuild: boolean;
}) {
  const { groupingId, projectId, from, mayBuild } = props;
  const state = useRequest((signal) => loadThemes(groupingId, signal), [groupingId]);
  const isRunning =
    state.status === 'ready' &&
    (state.data.grouping.state === 'running' || state.data.follow_up?.state === 'running');
  useReloadWhile(isRunning, state.reload);
  return (
    <Load state={state} loadingLabel="Loading the themes">
      {(found) => (
        <>
          <About found={found} from={from} mayBuild={mayBuild} onChanged={state.reload} />
          {found.themes.length > 0 && (
            <Card title={titleOf(found)}>
              <ThemeList
                themes={found.themes}
                total={found.themes.reduce((sum, it) => sum + it.size, 0)}
                projectId={projectId}
              />
            </Card>
          )}
        </>
      )}
    </Load>
  );
}

function titleOf({ themes }: Themes): string {
  const count = themes.filter((it) => it.kind !== 'other').length;
  return count === 0 ? 'The app finds no theme' : plural(count, 'theme', 'themes');
}

function About(props: { found: Themes; from: string; mayBuild: boolean; onChanged: () => void }) {
  const { found, from, mayBuild, onChanged } = props;
  const { grouping, follow_up: followUp } = found;
  const run = useStart<unknown>(onChanged);
  if (grouping.state === 'running') {
    return (
      <Working label="Comparing the questions" done={grouping.done} total={grouping.total}>
        {run.problem && <ErrorState problem={run.problem} compact />}
        {mayBuild && (
          <Button busy={run.busy} onClick={() => void run.run(() => stopGrouping(grouping.id))}>
            Stop
          </Button>
        )}
      </Working>
    );
  }
  if (grouping.state !== 'done') {
    return (
      <Notice
        tone={grouping.state === 'failed' ? 'bad' : 'warn'}
        title={grouping.problem ?? 'Somebody stopped this work'}
      >
        {grouping.next_step} The list of all failures is there without it.
      </Notice>
    );
  }
  return (
    <>
      {grouping.failures > grouping.total && (
        <Notice
          tone="info"
          title={`These are the newest ${formatNumber(grouping.total)} of ${formatNumber(grouping.failures)} failures`}
        >
          Choose a time or an agent in the list to group the others.
        </Notice>
      )}
      <Card
        title="Did they get smaller?"
        actions={
          mayBuild &&
          followUp?.state !== 'running' && (
            <Button busy={run.busy} onClick={() => void run.run(() => countAgain(grouping.id))}>
              {followUp?.counted_at ? 'Count again' : 'Count since then'}
            </Button>
          )
        }
      >
        <Counted followUp={followUp} />
        {run.problem && <ErrorState problem={run.problem} compact />}
        <KeyValueList
          items={[
            { label: 'Failures', value: formatNumber(grouping.total) },
            { label: 'From', value: from },
            { label: 'Made', value: `${formatDateTime(grouping.made_at)} by ${grouping.made_by}` },
          ]}
        />
      </Card>
    </>
  );
}

function Counted({ followUp }: { followUp: FollowUp | null }) {
  if (!followUp) {
    return (
      <p>
        Let the app count again after the next version, or after another prompt. It compares how
        often each theme came up before and since then.
      </p>
    );
  }
  if (followUp.state === 'running') {
    return <Working label="Counting" done={followUp.done} total={followUp.total} />;
  }
  return (
    <>
      {followUp.problem && (
        <Notice tone="bad" title={followUp.problem}>
          {followUp.next_step}
        </Notice>
      )}
      {followUp.counted_at && (
        <p>
          {followUp.requests === 0
            ? 'No request came since these themes were made'
            : `Compared with ${plural(followUp.requests, 'request', 'requests')} that came since then`}
          . Counted on {formatDateTime(followUp.counted_at)}.
        </p>
      )}
    </>
  );
}

function Working(props: { label: string; done: number; total: number; children?: ReactNode }) {
  const { label, done, total, children } = props;
  return (
    <div className="nx-stack">
      <Progress
        label={label}
        value={total > 0 ? done / total : null}
        detail={`${formatNumber(done)} of ${formatNumber(total)}`}
      />
      {children && <div>{children}</div>}
    </div>
  );
}

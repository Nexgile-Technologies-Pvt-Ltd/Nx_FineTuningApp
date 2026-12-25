/** One model line against new base models: start a test, follow it, and read the result. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  ConfirmDialog,
  DataTable,
  EmptyState,
  ErrorState,
  formatDateTime,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useParams } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { NewRetest } from './NewRetest';
import { RetestScheduleCard } from './RetestScheduleCard';
import { RetestTable } from './RetestTable';
import { costWords, isOpen, loadWords, RETEST_TOPIC, RetestLabel, timeWords } from './retestWords';
import { useAction } from './useAction';
import type { Retest, RetestPage } from './words';

export function RetestLineScreen() {
  const { lineId = '' } = useParams();
  const line = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/catalogue/retests/lines/{line_id}', {
          signal,
          params: { path: { line_id: lineId } },
        }),
      ),
    [lineId],
  );
  const reload = () => 'reload' in line && line.reload();
  useLiveReload([RETEST_TOPIC], reload);
  return (
    <div className="nx-stack">
      <PageHeader
        title={
          line.status === 'ready'
            ? `New base models for “${line.data.line_name}”`
            : 'New base models'
        }
        trail={<Link to="/catalogue/retests">Tests of new base models</Link>}
      >
        New models answer the same cases as the live version, and the release rules of this model
        line judge them. Nothing goes live from here.
      </PageHeader>
      <Load state={line} loadingLabel="Loading the model line">
        {(page) => <Page page={page} onChanged={reload} />}
      </Load>
    </div>
  );
}

function Page({ page, onChanged }: { page: RetestPage; onChanged: () => void }) {
  const open = page.tests.find(isOpen);
  const [newest, ...older] = page.tests.filter((test) => !isOpen(test));
  return (
    <>
      <Card title="What is live now">
        <KeyValueList
          items={[
            { label: 'Live version', value: page.live_version_name },
            { label: 'Its base model', value: page.live_model_name },
            {
              label: 'Test set',
              value:
                page.test_set_name &&
                `${page.test_set_name}, version ${page.test_set_version}, ${plural(page.cases, 'case', 'cases')}`,
            },
          ]}
        />
        {page.problem && (
          <Notice tone="warn" title={page.problem}>
            {page.next_step}
          </Notice>
        )}
      </Card>
      {open && <OpenTest test={open} onChanged={onChanged} />}
      {newest && <Result test={newest} projectId={page.project_id} />}
      {!open && !page.problem && <NewRetest page={page} onStarted={onChanged} />}
      <RetestScheduleCard page={page} onSaved={onChanged} />
      {older.length > 0 && <Older tests={older} />}
    </>
  );
}

function OpenTest({ test, onChanged }: { test: Retest; onChanged: () => void }) {
  const [stopping, setStopping] = useState(false);
  const path = { params: { path: { test_id: test.id } } };
  const asks = test.state === 'asks';
  const start = useAction(async () => {
    await unwrap(
      engine.POST('/api/v1/catalogue/retests/tests/{test_id}/start', {
        ...path,
        body: { seen_cost: test.cost.high },
      }),
    );
    announce('The test has started.');
    onChanged();
  });
  async function cancel() {
    await unwrap(engine.POST('/api/v1/catalogue/retests/tests/{test_id}/cancel', path));
    announce(asks ? 'The test does not start.' : 'The test was stopped.');
    setStopping(false);
    onChanged();
  }
  return (
    <Card title={asks ? 'New models were found' : 'Test that is running'}>
      <div className="nx-row">
        <RetestLabel test={test} />
        <span className="nx-hint">
          {asks ? 'Found by the schedule' : `Started by ${test.started_by}`} on{' '}
          {formatDateTime(test.created_at)}
        </span>
      </div>
      {test.says && <p role="status">{test.says}</p>}
      <KeyValueList
        items={[
          { label: 'Estimated cost', value: costWords(test.cost) },
          { label: 'Estimated time', value: timeWords(test.cost) },
          ...(asks ? [{ label: 'Still to load', value: loadWords(test.cost) }] : []),
        ]}
      />
      <RetestTable test={test} />
      {start.problem && <ErrorState problem={start.problem} />}
      <div className="nx-row">
        {asks && (
          <Button variant="primary" busy={start.busy} onClick={() => void start.run(undefined)}>
            Start this test
          </Button>
        )}
        <Button onClick={() => setStopping(true)}>{asks ? 'Do not start' : 'Stop the test'}</Button>
      </div>
      <ConfirmDialog
        open={stopping}
        title={asks ? 'Leave these models out?' : 'Stop this test?'}
        confirmLabel={asks ? 'Leave them out' : 'Stop the test'}
        cancelLabel={asks ? 'Keep the question' : 'Let it run'}
        onConfirm={cancel}
        onClose={() => setStopping(false)}
      >
        {asks
          ? 'The schedule does not suggest them again while this version is live. You can still test them yourself.'
          : 'Its downloads, test runs and trainings stop too. The results so far stay on this page.'}
      </ConfirmDialog>
    </Card>
  );
}

function Result({ test, projectId }: { test: Retest; projectId: string }) {
  const best = test.models.find((one) => one.model_id === test.best_model_id);
  const fit = `/fit?${new URLSearchParams({ project: projectId, line: test.line_id })}`;
  return (
    <Card title="Result of the last test">
      <div className="nx-row">
        <RetestLabel test={test} />
        <span className="nx-hint">{formatDateTime(test.ended_at)}</span>
      </div>
      <p>
        <strong>{test.headline}</strong>
      </p>
      {test.detail && <p>{test.detail}</p>}
      {test.next_step && <p>{test.next_step}</p>}
      {test.outcome === 'stop_tuning' && (
        <p>
          <Link to={fit}>
            {test.fit_verdict_id ? 'See the new answer of the fit check' : 'Open the fit check'}
          </Link>
          {!test.fit_verdict_id && ', and let it work out a new answer there.'}
        </p>
      )}
      {test.outcome === 'retune' && best?.version_id && (
        <p>
          <Link to={`/registry/versions/${best.version_id}`}>Open {best.version_name}</Link>
        </p>
      )}
      <RetestTable test={test} />
      <p className="nx-hint">
        Compared with {test.live_version_name} on {test.live_model_name}, with version{' '}
        {test.test_set_version} of “{test.test_set_name}”.
      </p>
    </Card>
  );
}

function Older({ tests }: { tests: Retest[] }) {
  return (
    <Card title="Earlier tests">
      <DataTable
        label="Earlier tests"
        layout="fit"
        rows={tests}
        rowId={(test) => test.id}
        whenEmpty={<EmptyState title="No earlier tests" />}
        columns={[
          { id: 'day', header: 'Day', minWidth: 10, cell: (test) => formatDateTime(test.ended_at) },
          {
            id: 'models',
            header: 'New models',
            grow: 2,
            minWidth: 12,
            cell: (test) => test.models.map((one) => one.model_name).join(', '),
          },
          {
            id: 'result',
            header: 'Result',
            grow: 3,
            minWidth: 14,
            cell: (test) => (
              <div>
                <RetestLabel test={test} />
                <div className="nx-hint">{test.headline}</div>
              </div>
            ),
          },
        ]}
      />
    </Card>
  );
}

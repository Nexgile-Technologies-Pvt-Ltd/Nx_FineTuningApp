/** Test the cheaper options before anybody tunes a model, all on the same test set (FIT-8). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  Load,
  SidePanel,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { engine } from '../../../app/engine';
import type { Line } from '../WithLine';
import { CompareForm } from './CompareForm';
import { type Comparison, ComparisonView } from './ComparisonView';
import { Prompts } from './Prompts';

/** How often a running test is looked at. */
const LOOK_AGAIN_MS = 3_000;

export function OptionsTab({ line, onChanged }: { line: Line; onChanged: () => void }) {
  const query = { line_id: line.id };
  const setup = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/options/setup', { params: { query }, signal })),
    [line.id],
  );
  const prompts = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/prompts', { params: { query }, signal })),
    [line.id],
  );
  const comparisons = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/options', { params: { query }, signal })),
    [line.id],
  );
  const running = comparisons.status === 'ready' && comparisons.data.some((it) => it.running);
  const { reload } = comparisons;
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(reload, LOOK_AGAIN_MS);
    return () => clearInterval(timer);
  }, [running, reload]);
  // the answer at the top may depend on a test that has just ended
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) onChanged();
    wasRunning.current = running;
  }, [running, onChanged]);

  return (
    <div className="nx-stack">
      <p>
        A better prompt, your own documents or a smaller model often do the job for far less than
        tuning. This test gives each of them the same questions.
      </p>
      <Load state={comparisons} loadingLabel="Loading the tests">
        {(all) =>
          all[0] ? (
            <>
              <ComparisonView comparison={all[0]} onChanged={reload} />
              <Earlier comparisons={all.slice(1)} />
            </>
          ) : (
            <EmptyState title="The cheaper options have not been tested yet">
              Choose a test set and the options below. Each option then answers the same questions.
            </EmptyState>
          )
        }
      </Load>
      <Load state={prompts} loadingLabel="Loading the prompts">
        {(found) => (
          <Load state={setup} loadingLabel="Looking for test sets and models">
            {(what) => (
              <>
                <Prompts line={line} prompts={found} setup={what} onChanged={prompts.reload} />
                <CompareForm
                  line={line}
                  prompts={found}
                  setup={what}
                  onStarted={() => {
                    reload();
                    prompts.reload(); // the app may have written a plain prompt
                  }}
                />
              </>
            )}
          </Load>
        )}
      </Load>
    </div>
  );
}

export type Setup = Schemas['FitOptionsSetup'];

const COLUMNS: ReadonlyArray<Column<Comparison>> = [
  { id: 'created', header: 'Started', cell: (it) => formatDateTime(it.created_at) },
  {
    id: 'test',
    header: 'Test set',
    cell: (it) => `${it.test_set_name}, version ${it.test_set_version}`,
  },
  { id: 'finding', header: 'Finding', grow: 2, cell: (it) => it.headline },
];

function Earlier({ comparisons }: { comparisons: Comparison[] }) {
  const [opened, setOpened] = useState<Comparison | null>(null);
  if (comparisons.length === 0) return null;
  return (
    <Card title="Earlier tests">
      <DataTable
        label="Earlier tests"
        layout="fit"
        columns={COLUMNS}
        rows={comparisons}
        rowId={(it) => it.id}
        onOpenRow={setOpened}
      />
      <SidePanel
        open={opened !== null}
        size="large"
        title={opened ? `Test of ${formatDateTime(opened.created_at)}` : ''}
        onClose={() => setOpened(null)}
      >
        {opened && <ComparisonView comparison={opened} />}
      </SidePanel>
    </Card>
  );
}

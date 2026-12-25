/** Does the training data teach facts that the base model does not know (FIT-13)? */
import { unwrap } from '@nexgile/api-client';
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
import type { Part } from '../verdict/words';
import type { Line } from '../WithLine';
import { ProbeForm } from './ProbeForm';
import { ProbeView } from './ProbeView';
import { SetAside } from './SetAside';
import { type Probe, percent } from './words';

/** How often a running probe is looked at. */
const LOOK_AGAIN_MS = 3_000;

export function FactsTab(props: {
  line: Line;
  projectId: string;
  onOpenPart: (part: Part) => void;
  onChanged: () => void;
}) {
  const { line, projectId, onOpenPart, onChanged } = props;
  const params = { query: { line_id: line.id } };
  const setup = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/fit/probes/setup', { params, signal })),
    [line.id],
  );
  const found = useRequest(
    async (signal) => {
      const [probes, { mark }] = await Promise.all([
        unwrap(engine.GET('/api/v1/fit/probes', { params, signal })),
        unwrap(engine.GET('/api/v1/fit/probe-mark', { params, signal })),
      ]);
      return { probes, mark };
    },
    [line.id],
  );
  const { reload } = found;
  const running =
    found.status === 'ready' && found.data.probes.some((it) => it.state === 'running');
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(reload, LOOK_AGAIN_MS);
    return () => clearInterval(timer);
  }, [running, reload]);
  // the answer at the top may say something else once a probe has ended
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) onChanged();
    wasRunning.current = running;
  }, [running, onChanged]);

  return (
    <div className="nx-stack">
      <p>
        The app draws training rows at random, asks the base model each question several times, and
        lets the graders of your test set check the answers. It shows what the model can say now,
        not what it could learn, and a badly worded question or a strict grader also makes a row
        look unknown.
      </p>
      <Load state={found} loadingLabel="Loading what the model knows">
        {({ probes, mark }) => (
          <>
            <SetAside
              line={line}
              mark={mark}
              onChanged={() => {
                reload();
                onChanged();
              }}
            />
            {probes[0] ? (
              <ProbeView
                key={probes[0].id}
                line={line}
                projectId={projectId}
                probe={probes[0]}
                setAside={mark !== null}
                onOpenPart={onOpenPart}
                onChanged={reload}
              />
            ) : (
              <EmptyState title="The base model has not been asked yet">
                Choose a dataset and the model that you want to tune. You see the cost before
                anything starts.
              </EmptyState>
            )}
            <Load state={setup} loadingLabel="Looking for datasets and models">
              {(what) => (
                <ProbeForm line={line} setup={what} isRunning={running} onStarted={reload} />
              )}
            </Load>
            <Earlier
              line={line}
              projectId={projectId}
              probes={probes.slice(1)}
              onOpenPart={onOpenPart}
              onChanged={reload}
            />
          </>
        )}
      </Load>
    </div>
  );
}

const COLUMNS: ReadonlyArray<Column<Probe>> = [
  { id: 'started', header: 'Started', cell: (it) => formatDateTime(it.started_at) },
  { id: 'dataset', header: 'Dataset', cell: (it) => it.dataset_name },
  { id: 'model', header: 'Base model', cell: (it) => it.model_name },
  {
    id: 'unknown',
    header: 'Unknown',
    align: 'end',
    cell: (it) => {
      const share = it.result.shares.find((one) => one.group === 'unknown');
      return share && share.percent !== null
        ? `${percent(share.percent)} of ${it.result.results}`
        : 'no result';
    },
  },
];

function Earlier(props: {
  line: Line;
  projectId: string;
  probes: Probe[];
  onOpenPart: (part: Part) => void;
  onChanged: () => void;
}) {
  const { probes, ...rest } = props;
  const [opened, setOpened] = useState<Probe | null>(null);
  if (probes.length === 0) return null;
  return (
    <Card title="Earlier checks">
      <DataTable
        label="Earlier checks"
        layout="fit"
        columns={COLUMNS}
        rows={probes}
        rowId={(it) => it.id}
        onOpenRow={setOpened}
      />
      <SidePanel
        open={opened !== null}
        size="large"
        title={opened ? `Check of ${formatDateTime(opened.started_at)}` : ''}
        onClose={() => setOpened(null)}
      >
        {opened && <ProbeView {...rest} probe={opened} setAside />}
      </SidePanel>
    </Card>
  );
}

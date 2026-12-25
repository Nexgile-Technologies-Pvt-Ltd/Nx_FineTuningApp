/** What tuning would cost for one model line, and when it would pay back (FIT-5). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  formatDateTime,
  Load,
  Notice,
  SelectField,
  SidePanel,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import { newest, usePriceBook } from '../prices';
import type { Line } from '../WithLine';
import { EstimateForm } from './EstimateForm';
import { OUTCOMES, Outcome, ResultView } from './ResultView';
import type { Estimate, Inputs } from './values';

export function EstimateTab({ line, onSaved }: { line: Line; onSaved: () => void }) {
  const [round, setRound] = useState(0);
  const prices = usePriceBook();
  const saved = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/estimates', {
          params: { query: { line_id: line.id, limit: 50 } },
          signal,
        }),
      ),
    [line.id, round],
  );
  return (
    <Load state={prices} loadingLabel="Loading the price book">
      {(book) => (
        <Load state={saved} loadingLabel="Loading the estimates">
          {(estimates) => (
            <Editor
              // a saved estimate starts the form again from its own numbers
              key={estimates.items[0]?.id ?? 'new'}
              line={line}
              estimates={estimates.items}
              models={newest(book.items, 'token')}
              gpus={newest(book.items, 'gpu')}
              onSaved={() => {
                setRound(round + 1);
                onSaved();
              }}
            />
          )}
        </Load>
      )}
    </Load>
  );
}

function Editor(props: {
  line: Line;
  estimates: Estimate[];
  models: Schemas['PriceView'][];
  gpus: Schemas['PriceView'][];
  onSaved: () => void;
}) {
  const { line, estimates, models, gpus, onSaved } = props;
  const latest = estimates[0];
  const [start, setStart] = useState<Inputs | null>(latest?.inputs ?? null);
  const [task, setTask] = useState<string | null>(null);
  // What the app knows now. The first estimate starts from it, and later ones only on request.
  const proposal = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/fit/estimates/proposal', {
          params: { query: { line_id: line.id, ...(task !== null && { task }) } },
          signal,
        }),
      ),
    [line.id, task],
  );
  return (
    <div className="nx-stack">
      {latest && latest.changed_since.length > 0 && (
        <Notice tone="warn" title="The saved estimate is out of date">
          {latest.changed_since.join(' ')} Check the numbers below, and save a new estimate.
        </Notice>
      )}
      <Load state={proposal} loadingLabel="Looking up the token use, prices and dataset">
        {(found) => (
          <>
            <Card title="Where the first numbers come from">
              <ul>
                {found.notes.map((note) => (
                  <li key={note}>{note}</li>
                ))}
              </ul>
              {found.tasks.length > 1 && (
                <SelectField<string>
                  label="Task in the imported token use"
                  placeholder="Choose a task"
                  value={task ?? found.inputs.task ?? ''}
                  onChange={(name) => {
                    setTask(name);
                    setStart(null);
                  }}
                  options={found.tasks.map((name) => ({ value: name, label: name }))}
                />
              )}
              {start !== null && (
                <div>
                  <Button onClick={() => setStart(null)}>Start again from these numbers</Button>
                </div>
              )}
            </Card>
            <EstimateForm
              key={start === null ? `proposal ${found.inputs.task ?? ''}` : 'saved'}
              line={line}
              start={start ?? found.inputs}
              models={models}
              gpus={gpus}
              onSaved={onSaved}
            />
          </>
        )}
      </Load>
      <History estimates={estimates} />
    </div>
  );
}

const COLUMNS: ReadonlyArray<Column<Estimate>> = [
  { id: 'created', header: 'Saved', cell: (it) => formatDateTime(it.created_at) },
  { id: 'outcome', header: 'Answer', cell: (it) => <Outcome outcome={it.result.outcome} /> },
  { id: 'why', header: 'Finding', cell: (it) => it.result.headline },
];

function History({ estimates }: { estimates: Estimate[] }) {
  const [opened, setOpened] = useState<Estimate | null>(null);
  if (estimates.length === 0) return null;
  return (
    <Card title="Saved estimates">
      <p>A saved estimate never changes. The newest one decides whether a run may start.</p>
      <DataTable
        label="Saved estimates"
        layout="fit"
        columns={COLUMNS}
        rows={estimates}
        rowId={(it) => it.id ?? ''}
        onOpenRow={setOpened}
      />
      <SidePanel
        open={opened !== null}
        size="large"
        title={opened ? `Estimate of ${formatDateTime(opened.created_at)}` : ''}
        onClose={() => setOpened(null)}
      >
        {opened && (
          <div className="nx-stack">
            {opened.changed_since.length > 0 && (
              <Notice tone="warn" title={`${OUTCOMES[opened.result.outcome].label}, out of date`}>
                {opened.changed_since.join(' ')}
              </Notice>
            )}
            <ResultView result={opened.result} months={opened.inputs.months} />
          </div>
        )}
      </SidePanel>
    </Card>
  );
}

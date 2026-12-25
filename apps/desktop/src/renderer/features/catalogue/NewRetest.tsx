/** Choose new base models, see what a test costs, then start it. */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatCompact,
  KeyValueList,
  Notice,
  plural,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { costWords, loadWords, timeWords, tokenWords } from './retestWords';
import { useAction } from './useAction';
import { type RetestOffer, type RetestPage, type RetestPlan, RunsHereLabel } from './words';

const MOST = 5;

const columns: Column<RetestOffer>[] = [
  {
    id: 'name',
    header: 'Model',
    grow: 2,
    minWidth: 12,
    cell: (one) => (
      <div>
        {one.name}
        <div className="nx-hint">
          {[one.publisher, one.was_tested && 'tested against this version before']
            .filter(Boolean)
            .join(', ')}
        </div>
      </div>
    ),
    sortValue: (one) => one.name,
  },
  {
    id: 'size',
    header: 'Parameters',
    align: 'end',
    minWidth: 9,
    cell: (one) => formatCompact(one.parameters),
    sortValue: (one) => one.parameters,
  },
  {
    id: 'here',
    header: 'Runs here',
    minWidth: 9,
    cell: (one) => <RunsHereLabel result={one.runs_here} />,
  },
  {
    id: 'files',
    header: 'Files',
    minWidth: 10,
    cell: (one) => (one.is_here ? 'On this computer' : 'Loaded at the start'),
  },
];

export function NewRetest({ page, onStarted }: { page: RetestPage; onStarted: () => void }) {
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const [tune, setTune] = useState(false);
  const [plan, setPlan] = useState<RetestPlan | null>(null);
  const body = { model_ids: [...chosen], tune };
  const params = { path: { line_id: page.line_id } };
  const estimate = useAction(async () => {
    const url = '/api/v1/catalogue/retests/lines/{line_id}/plan';
    setPlan(await unwrap(engine.POST(url, { params, body })));
  });
  const start = useAction(async () => {
    const url = '/api/v1/catalogue/retests/lines/{line_id}/tests';
    const seen = plan?.cost.high ?? null;
    await unwrap(engine.POST(url, { params, body: { ...body, seen_cost: seen } }));
    announce('The test has started.');
    setChosen(new Set());
    setPlan(null);
    onStarted();
  });
  const change = (work: () => void) => {
    work();
    setPlan(null);
  };
  const nothingToDo =
    plan?.models.every((one) => one.not_tested && (!tune || one.not_tuned)) ?? false;
  return (
    <Card title="Test new base models">
      <DataTable
        label="New base models for this model line"
        layout="fit"
        columns={columns}
        rows={page.offers}
        rowId={(one) => one.model_id}
        selected={chosen}
        onSelectedChange={(next) => change(() => setChosen(next))}
        whenEmpty={
          <EmptyState title="There is no other model for this model line">
            Import a model, or look at the rules for models.
          </EmptyState>
        }
      />
      {page.left_out > 0 && (
        <p className="nx-hint">
          {plural(page.left_out, 'model is', 'models are')} not offered, because the terms or a rule
          do not allow this use. See them in the <Link to="/catalogue">model catalogue</Link>.
        </p>
      )}
      <CheckboxField
        label="Also tune a candidate on each new model"
        hint="With the same data and the same choices as the live version. It is only done when no new model is good enough without tuning."
        checked={tune}
        onChange={(value) => change(() => setTune(value))}
      />
      {estimate.problem && <ErrorState problem={estimate.problem} />}
      {plan && <PlanView plan={plan} tune={tune} nothingToDo={nothingToDo} />}
      {start.problem && <ErrorState problem={start.problem} />}
      <div className="nx-row">
        {plan ? (
          <Button
            variant="primary"
            busy={start.busy}
            onClick={() => void start.run(undefined)}
            blockedReason={nothingToDo ? 'None of these models can be tested now.' : undefined}
          >
            Start the test
          </Button>
        ) : (
          <Button
            variant="primary"
            busy={estimate.busy}
            onClick={() => void estimate.run(undefined)}
            blockedReason={
              chosen.size === 0
                ? 'No model is chosen. Choose at least one.'
                : chosen.size > MOST
                  ? `${chosen.size} models are chosen. A test can have ${MOST}. Choose fewer.`
                  : undefined
            }
          >
            Estimate the cost
          </Button>
        )}
      </div>
    </Card>
  );
}

function PlanView(props: { plan: RetestPlan; tune: boolean; nothingToDo: boolean }) {
  const { plan, tune, nothingToDo } = props;
  const { cost, models } = plan;
  const left = models.filter((one) => one.not_tested || (tune && one.not_tuned));
  return (
    <section className="nx-stack" aria-label="Estimate">
      <h3>Before you start</h3>
      {!nothingToDo && (
        <KeyValueList
          items={[
            { label: 'Cost', value: costWords(cost) },
            { label: 'Time', value: timeWords(cost) },
            { label: 'To load', value: loadWords(cost) },
          ]}
        />
      )}
      {!nothingToDo && cost.notes.length > 0 && (
        <ul className="nx-hint">
          {cost.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
      {left.length > 0 && (
        <Notice
          tone="warn"
          title={nothingToDo ? 'This test cannot be done now' : 'Some of it cannot be done'}
        >
          <ul>
            {left.map((one) => (
              <li key={one.model_id}>
                <Link to={`/catalogue/models/${one.model_id}`}>{one.model_name}</Link>
                {one.not_tested && `, not tested: ${one.not_tested}`}
                {tune &&
                  one.not_tuned &&
                  one.not_tuned !== one.not_tested &&
                  `, no candidate: ${one.not_tuned}`}
              </li>
            ))}
          </ul>
        </Notice>
      )}
      {tune && (
        <ul>
          {models
            .filter((one) => one.training && !one.not_tuned)
            .map((one) => (
              <li key={one.model_id}>
                Training with {one.model_name}: {one.training?.headline}{' '}
                {tokenWords(one.tokens) ??
                  'Its tokens are counted when its files are here. If the training then costs more than this estimate, it is not started.'}
              </li>
            ))}
        </ul>
      )}
    </section>
  );
}

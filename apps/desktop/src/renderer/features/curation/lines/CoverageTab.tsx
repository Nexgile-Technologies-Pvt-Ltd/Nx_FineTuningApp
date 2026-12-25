import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  CheckboxField,
  EmptyState,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  NumberField,
  parseNumber,
  plural,
  SelectField,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { pathTo } from '../project';
import { RunNotice } from '../RunNotice';
import { useRun } from '../requests';
import { useOne } from '../useOne';
import { Conflicts } from './Conflicts';
import { DoesItHelp } from './DoesItHelp';
import { Terms } from './Terms';
import { BASE, type Line } from './words';

type Model = { id: string; name: string; allowed: boolean };

/** What each model line has for the terms of the map, and whether the map helps it. */
export function CoverageTab({ projectId }: { projectId: string }) {
  const [chosen, setChosen] = useState('');
  const state = useRequest(
    async (signal) => {
      const query = { params: { query: { project_id: projectId } }, signal };
      const [lines, models] = await Promise.all([
        unwrap(engine.GET('/api/v1/curation/map/lines', query)),
        unwrap(engine.GET('/api/v1/curation/classification/models', query)),
      ]);
      return { lines, models };
    },
    [projectId],
  );
  return (
    <Load state={state} loadingLabel="Loading the model lines">
      {({ lines, models }) => {
        const line = lines.find((it) => it.line_id === chosen) ?? lines[0];
        if (!line) {
          return (
            <Card title="The map for your models">
              <EmptyState title="This project has no model line yet">
                A model line has the datasets, trainings and tests of one task.
              </EmptyState>
            </Card>
          );
        }
        return (
          <div className="nx-stack">
            {lines.length > 1 && (
              <SelectField
                label="Model line"
                value={line.line_id}
                onChange={setChosen}
                options={lines.map((it) => ({ value: it.line_id, label: it.line_name }))}
              />
            )}
            <OneLine
              key={line.line_id}
              line={line}
              models={models}
              reload={state.status === 'ready' ? state.reload : () => undefined}
            />
          </div>
        );
      }}
    </Load>
  );
}

function OneLine({ line, models, reload }: { line: Line; models: Model[]; reload: () => void }) {
  // After a count the lists begin again.
  const [round, setRound] = useState(0);
  const refresh = useCallback(() => {
    reload();
    setRound((now) => now + 1);
  }, [reload]);
  if (line.terms === 0) {
    return (
      <Card title={line.line_name}>
        <EmptyState title="The concept map has no confirmed terms">
          <Link to={pathTo('?tab=map', line.project_id)}>Draft or import a map</Link>
        </EmptyState>
      </Card>
    );
  }
  return (
    <>
      <Count line={line} models={models} onDone={refresh} />
      {line.counted_at && (
        <>
          <Terms key={`terms ${round}`} line={line} onChanged={reload} />
          {(line.compared_at || line.conflicts > 0) && (
            <Conflicts key={`answers ${round}`} line={line} onChanged={reload} />
          )}
        </>
      )}
      <DoesItHelp key={`trial ${round}`} line={line} onChanged={reload} />
    </>
  );
}

function Count(props: { line: Line; models: Model[]; onDone: () => void }) {
  const { line, models, onDone } = props;
  const { settings } = line;
  const work = useRun(line.run, onDone);
  const allowed = models.filter((it) => it.allowed);
  const [dataset, setDataset] = useState(line.chosen_dataset_id ?? 'newest');
  const [pairs, setPairs] = useState(String(settings.fewest_pairs));
  const [cases, setCases] = useState(String(settings.fewest_cases));
  const [answers, setAnswers] = useState(false);
  const [model, setModel] = useState(
    allowed.find((it) => it.id === settings.model_id)?.id ?? 'none',
  );
  const { busy, problem, run } = useOne(() => undefined);
  const numbers = [parseNumber(pairs), parseNumber(cases)] as const;
  const isGood = (it: number | null, least: number) =>
    it !== null && Number.isInteger(it) && it >= least && it <= 1000;
  const goodPairs = isGood(numbers[0], 1);
  const goodCases = isGood(numbers[1], 0);
  let blocked: string | null = null;
  if (work.active) blocked = 'Wait until the work above ends.';
  else if (!goodPairs || !goodCases) blocked = 'Correct the numbers first.';
  else if (answers && model === 'none') blocked = 'Choose a model first.';

  const count = () =>
    run(
      'count',
      async () => {
        const path = { params: { path: { line_id: line.line_id } } };
        await unwrap(
          engine.PUT(`${BASE}/settings`, {
            ...path,
            body: {
              fewest_pairs: numbers[0] ?? settings.fewest_pairs,
              fewest_cases: numbers[1] ?? settings.fewest_cases,
              model_id: model === 'none' ? null : model,
            },
          }),
        );
        await work.start(() =>
          unwrap(
            engine.POST(`${BASE}/counts`, {
              ...path,
              body: {
                dataset_version_id: dataset === 'newest' ? null : dataset,
                compare_answers: answers,
              },
            }),
          ),
        );
      },
      'The app counts.',
    );

  return (
    <Card title={line.line_name}>
      <p>
        For each confirmed term of the concept map: how many question-answer pairs and how many test
        cases speak of it. So you see what this model line has not learnt, and what no test asks.
      </p>
      <RunNotice
        run={work.run}
        problem={work.problem}
        label="Counting"
        unit="steps"
        stopped="Count again to bring the numbers up to date."
        onTell={(what) => void work.tell(what)}
      />
      {line.counted_at && <Numbers line={line} />}
      <div className="cur-two">
        <SelectField
          label="Dataset"
          value={dataset}
          onChange={setDataset}
          options={[
            { value: 'newest', label: 'Always the newest one' },
            ...line.datasets.map((it) => ({
              value: it.id,
              label: `${it.name}, version ${formatNumber(it.number)}`,
            })),
          ]}
        />
        <NumberField
          label="Pairs that a term should have"
          value={pairs}
          onChange={setPairs}
          error={goodPairs ? null : 'Enter 1 to 1,000.'}
        />
        <NumberField
          label="Test cases that a term should have"
          value={cases}
          onChange={setCases}
          error={goodCases ? null : 'Enter 0 to 1,000.'}
        />
        <CheckboxField
          label="Also look for answers that contradict each other"
          hint="A model on this computer reads the pairs. This takes longer than counting."
          checked={answers}
          onChange={setAnswers}
        />
        {answers && (
          <SelectField
            label="Model"
            value={model}
            onChange={setModel}
            options={[
              { value: 'none', label: 'No model is chosen' },
              ...allowed.map((it) => ({ value: it.id, label: it.name })),
            ]}
          />
        )}
      </div>
      {problem && <ErrorState problem={problem} compact />}
      <div className="cur-put">
        <Button
          variant={line.counted_at ? 'secondary' : 'primary'}
          busy={busy !== null}
          blockedReason={blocked}
          onClick={() => void count()}
        >
          {line.counted_at ? 'Count again' : 'Count'}
        </Button>
      </div>
    </Card>
  );
}

function Numbers({ line }: { line: Line }) {
  return (
    <>
      {line.is_old && (
        <Notice tone="warn" title="These numbers are old.">
          The dataset or the map has changed since. Count again.
        </Notice>
      )}
      {!line.dataset && (
        <Notice tone="info" title="This model line has no dataset yet, so no term has a pair." />
      )}
      <KeyValueList
        items={[
          {
            label: 'Terms with too little',
            value: `${formatNumber(line.thin_terms)} of ${formatNumber(line.terms)}`,
          },
          { label: 'Pairs', value: formatNumber(line.pairs) },
          {
            label: 'Test cases',
            value:
              line.blind_cases > 0
                ? `${formatNumber(line.cases)}, and ${plural(line.blind_cases, 'blind case', 'blind cases')} that no number here counts`
                : formatNumber(line.cases),
          },
          { label: 'Counted', value: formatDateTime(line.counted_at) },
        ]}
      />
    </>
  );
}

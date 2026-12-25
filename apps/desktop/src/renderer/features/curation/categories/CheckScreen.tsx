import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  ErrorState,
  formatNumber,
  formatShare,
  Load,
  Notice,
  NumberField,
  PageHeader,
  parseNumber,
  plural,
  type Problem,
  Progress,
  SelectField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { NoProject, projectOf, Trail } from '../project';
import { Preview } from './Assignments';
import { type Category, loadOverview, options } from './words';

type Label = Schemas['CategoryLabel'];
type Quality = Schemas['CategoryQualityReport'];
type Rate = Schemas['HitRate'];

/** A person sorts documents without seeing the answer of the app, and both are compared. */
export function CheckScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  const state = useRequest(
    async (signal) => {
      const query = { project_id: projectId ?? '' };
      const [overview, labels, quality] = await Promise.all([
        loadOverview(projectId ?? '', signal),
        unwrap(
          engine.GET('/api/v1/curation/labels', {
            params: { query: { ...query, limit: 200 } },
            signal,
          }),
        ),
        unwrap(engine.GET('/api/v1/curation/labels/quality', { params: { query }, signal })),
      ]);
      return { overview, labels: labels.items, quality };
    },
    [projectId],
  );
  if (!projectId) return <NoProject />;
  const reload = state.status === 'ready' ? state.reload : () => undefined;
  return (
    <div className="nx-stack">
      <PageHeader title="How often is it right?" trail={<Trail projectId={projectId} />}>
        Sort a few documents by hand. You do not see the answer of the app, so that it cannot sway
        you. Then compare.
      </PageHeader>
      <Load state={state} loadingLabel="Loading your sample">
        {({ overview, labels, quality }) =>
          overview.categories.length === 0 ? (
            <EmptyState title="There are no categories yet">
              Add categories first, under “Categories and rules”.
            </EmptyState>
          ) : (
            <>
              <Sample
                projectId={projectId}
                categories={overview.categories}
                labels={labels}
                reload={reload}
              />
              <Result quality={quality} limit={overview.settings.limit} />
            </>
          )
        }
      </Load>
    </div>
  );
}

function Sample(props: {
  projectId: string;
  categories: Category[];
  labels: Label[];
  reload: () => void;
}) {
  const { projectId, categories, labels, reload } = props;
  const [count, setCount] = useState('20');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const next = labels.find((label) => label.category_id === null);
  const done = labels.filter((label) => label.category_id !== null).length;
  const wanted = parseNumber(count);
  const wrong =
    wanted === null || !Number.isInteger(wanted) || wanted < 1 || wanted > 200
      ? 'Enter a whole number from 1 to 200.'
      : null;

  async function run(work: () => Promise<unknown>) {
    setBusy(true);
    setProblem(null);
    try {
      await work();
      reload();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="Your sample">
      {labels.length > 0 && (
        <Progress
          label="Sorted by hand"
          value={done / labels.length}
          detail={`${formatNumber(done)} of ${formatNumber(labels.length)} documents`}
        />
      )}
      {next ? (
        <SortOne key={next.id} label={next} categories={categories} busy={busy} onSort={run} />
      ) : (
        <form
          className="cur-draw"
          onSubmit={(event) => {
            event.preventDefault();
            if (!wrong)
              void run(() =>
                unwrap(
                  engine.POST('/api/v1/curation/labels', {
                    body: { project_id: projectId, count: wanted ?? 20 },
                  }),
                ),
              );
          }}
        >
          <NumberField
            label="How many documents"
            hint="They are chosen by chance. Documents that you sorted before are left out."
            value={count}
            onChange={setCount}
            error={wrong}
          />
          <Button type="submit" icon="add" busy={busy}>
            {labels.length === 0 ? 'Choose documents' : 'Choose more documents'}
          </Button>
        </form>
      )}
      {problem && <ErrorState problem={problem} compact />}
    </Card>
  );
}

function SortOne(props: {
  label: Label;
  categories: Category[];
  busy: boolean;
  onSort: (work: () => Promise<unknown>) => Promise<void>;
}) {
  const { label, categories, busy, onSort } = props;
  const [category, setCategory] = useState('');
  return (
    <section className="nx-stack">
      <h3>{label.document_name}</h3>
      <Preview documentId={label.document_id} />
      <form
        className="cur-draw"
        onSubmit={(event) => {
          event.preventDefault();
          if (category)
            void onSort(() =>
              unwrap(
                engine.PUT('/api/v1/curation/labels/{label_id}', {
                  params: { path: { label_id: label.id } },
                  body: { category_id: category },
                }),
              ),
            );
        }}
      >
        <SelectField
          label="It belongs to"
          value={category}
          onChange={setCategory}
          options={[{ value: '', label: 'Choose a category' }, ...options(categories)]}
        />
        <Button
          type="submit"
          variant="primary"
          busy={busy}
          blockedReason={category ? null : 'Choose a category first.'}
        >
          Save and show the next one
        </Button>
      </form>
    </section>
  );
}

export function rateText(rate: Rate): string {
  return rate.share === null
    ? 'not measured'
    : `${formatNumber(rate.right)} of ${formatNumber(rate.total)} (${formatShare(rate.share)})`;
}

function rangeText(rate: Rate): string {
  return rate.low === null || rate.high === null
    ? 'not measured'
    : `${formatShare(rate.low)} and ${formatShare(rate.high)}`;
}

function Result({ quality, limit }: { quality: Quality; limit: number }) {
  const { all, above_limit: above, categories, labelled, without_answer: missing } = quality;
  if (labelled === 0) {
    return (
      <Card title="Result">
        <EmptyState title="Not measured">
          Without your sample nobody knows how often the app is right for your documents.
        </EmptyState>
      </Card>
    );
  }
  const columns: Array<Column<Schemas['CategoryHitRate']>> = [
    { id: 'name', header: 'Category', cell: (row) => row.name, minWidth: 10 },
    {
      id: 'belongs',
      header: 'You said so, and the app too',
      cell: (row) => rateText(row.belongs_here),
      minWidth: 11,
    },
    {
      id: 'said',
      header: 'The app said so, and you too',
      cell: (row) => rateText(row.app_said_so),
      minWidth: 11,
    },
  ];
  return (
    <Card title="Result">
      {missing > 0 && (
        <Notice
          tone="warn"
          title={`The model has not read ${plural(missing, 'document', 'documents')} of your sample yet.`}
        >
          Choose a model and sort all documents. Then the answers can be compared.
        </Notice>
      )}
      {all.total > 0 && (
        <>
          <p>{`The app and you agree on ${rateText(all)}. The true share lies likely between ${rangeText(all)}.`}</p>
          <p>
            {`Of the answers with at least ${formatShare(limit)} confidence, which nobody looks at, ${rateText(above)} are right.`}
          </p>
          <DataTable
            label="How often the app was right for each category"
            columns={columns}
            rows={categories}
            rowId={(row) => row.category_id}
            layout="fit"
          />
          <p className="nx-hint">
            “Likely between” is the 95% interval: a small sample gives a wide one.
          </p>
        </>
      )}
    </Card>
  );
}

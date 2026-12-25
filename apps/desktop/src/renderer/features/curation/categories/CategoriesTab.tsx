import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  formatShare,
  KeyValueList,
  Load,
  Notice,
  plural,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { pathTo } from '../project';
import { RunNotice } from '../RunNotice';
import { useRun } from '../requests';
import { Assignments } from './Assignments';
import { type Category, loadOverview, type Overview } from './words';

type Quality = Schemas['CategoryQualityReport'];

export function CategoriesTab({ projectId }: { projectId: string }) {
  const state = useRequest(
    async (signal) => {
      const [overview, quality] = await Promise.all([
        loadOverview(projectId, signal),
        unwrap(
          engine.GET('/api/v1/curation/labels/quality', {
            params: { query: { project_id: projectId } },
            signal,
          }),
        ),
      ]);
      return { overview, quality };
    },
    [projectId],
  );
  return (
    <Load state={state} loadingLabel="Loading the categories">
      {({ overview, quality }) => (
        <Sorted
          projectId={projectId}
          overview={overview}
          quality={quality}
          reload={state.status === 'ready' ? state.reload : () => undefined}
        />
      )}
    </Load>
  );
}

function Sorted(props: {
  projectId: string;
  overview: Overview;
  quality: Quality;
  reload: () => void;
}) {
  const { projectId, overview, quality, reload } = props;
  const [round, setRound] = useState(0);
  const refresh = useCallback(() => {
    reload();
    setRound((now) => now + 1);
  }, [reload]);
  const { run, problem, start, stop } = useRun(overview.run, refresh);
  const { categories, settings } = overview;
  const waiting = overview.review.reduce((sum, row) => sum + row.documents, 0);
  const total = overview.assigned + waiting;
  const list = <Link to={pathTo('/categories', projectId)}>Categories and rules</Link>;

  if (categories.length === 0) {
    return (
      <Card title="Categories">
        <EmptyState title="There are no categories yet" action={list}>
          Type or paste your own list, take the folders, or let a model on this computer suggest
          some. Only documents with a category are used for training.
        </EmptyState>
      </Card>
    );
  }
  return (
    <div className="nx-stack">
      <Card
        title="Categories"
        actions={
          <>
            {list}
            <Link to={pathTo('/categories/check', projectId)}>How often is it right?</Link>
            <Button
              variant="primary"
              icon="play"
              busy={run?.state === 'running'}
              onClick={() =>
                void start(() =>
                  unwrap(
                    engine.POST('/api/v1/curation/classification/runs', {
                      body: { project_id: projectId },
                    }),
                  ),
                )
              }
            >
              Sort all documents
            </Button>
          </>
        }
      >
        <RunNotice
          run={run}
          problem={problem}
          label="Sorting documents into categories"
          onStop={() => void stop()}
        />
        {settings.model_id === null && (
          <Notice
            tone="info"
            title="No model is chosen, so only you and your folder rules sort documents."
          >
            Choose one under “Categories and rules”.
          </Notice>
        )}
        {total > 0 && (
          <KeyValueList
            items={[
              { label: 'With a category', value: formatNumber(overview.assigned) },
              {
                label: 'Waiting for a person',
                value: waiting === 0 ? '0' : `${formatNumber(waiting)}, not used for training`,
              },
              { label: 'Limit for low confidence', value: formatShare(settings.limit) },
            ]}
          />
        )}
        <Right quality={quality} projectId={projectId} asked={settings.model_id !== null} />
        <Hints overview={overview} />
        <CategoryTable categories={categories} total={overview.assigned} />
      </Card>
      {total > 0 && (
        <Assignments
          key={round}
          projectId={projectId}
          overview={overview}
          first={waiting > 0 ? 'review' : 'all'}
          onChanged={reload}
        />
      )}
    </div>
  );
}

/** How often the app was right, or that nobody knows. */
function Right(props: { quality: Quality; projectId: string; asked: boolean }) {
  const { quality, projectId, asked } = props;
  if (!asked) return null;
  const link = <Link to={pathTo('/categories/check', projectId)}>Open the check</Link>;
  const { share, right, total } = quality.all;
  if (share === null) {
    return (
      <Notice tone="info" title="How often the model is right: not measured." action={link}>
        Sort a few documents by hand without seeing its answer to get the number.
      </Notice>
    );
  }
  return (
    <Notice
      tone="info"
      title={`On your sample, the model was right for ${formatNumber(right)} of ${formatNumber(total)} documents (${formatShare(share)}).`}
      action={link}
    />
  );
}

function Hints({ overview }: { overview: Overview }) {
  const name = (id: string) => overview.categories.find((row) => row.id === id)?.name ?? '';
  const empty = overview.hints.filter((hint) => hint.kind === 'empty');
  const large = overview.hints.filter((hint) => hint.kind === 'nearly_all');
  return (
    <>
      {large.map((hint) => (
        <Notice
          key={hint.category_id}
          tone="warn"
          title={`“${name(hint.category_id)}” holds ${formatShare(hint.share)} of all sorted documents.`}
        >
          If these documents differ from each other, split the category.
        </Notice>
      ))}
      {empty.length > 0 && (
        <Notice
          tone="warn"
          title={`${plural(empty.length, 'category has', 'categories have')} no documents: ${empty
            .map((hint) => name(hint.category_id))
            .join(', ')}.`}
        >
          Remove what you do not need, or describe better what belongs there.
        </Notice>
      )}
    </>
  );
}

function CategoryTable({ categories, total }: { categories: Category[]; total: number }) {
  const columns: Array<Column<Category>> = [
    {
      id: 'name',
      header: 'Category',
      cell: (row) => row.name,
      sortValue: (row) => row.name,
    },
    {
      id: 'description',
      header: 'What belongs here',
      cell: (row) => row.description || 'not described',
      minWidth: 14,
      grow: 3,
    },
    {
      id: 'documents',
      header: 'Documents',
      cell: (row) =>
        total > 0
          ? `${formatNumber(row.documents)} (${formatShare(row.documents / total)})`
          : formatNumber(row.documents),
      sortValue: (row) => row.documents,
      align: 'end',
    },
  ];
  return (
    <DataTable
      label="Categories"
      columns={columns}
      rows={categories}
      rowId={(row) => row.id}
      layout="fit"
    />
  );
}

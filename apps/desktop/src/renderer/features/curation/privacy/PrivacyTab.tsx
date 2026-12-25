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
  SelectField,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../../app/engine';
import { pathTo } from '../project';
import { RunNotice } from '../RunNotice';
import { asPage, useRun } from '../requests';
import {
  type CheckedDocument,
  DocumentStatus,
  listOf,
  STATUS_OPTIONS,
  type StatusFilter,
} from './words';

type Summary = Schemas['PrivacySummary'];
type Measurement = Schemas['PrivacyMeasurement'];

export function PrivacyTab({ projectId }: { projectId: string }) {
  const state = useRequest(
    async (signal) => {
      const query = { params: { query: { project_id: projectId } }, signal };
      const [summary, measured] = await Promise.all([
        unwrap(engine.GET('/api/v1/curation/privacy/summary', query)),
        unwrap(engine.GET('/api/v1/curation/privacy/measurements/latest', query)),
      ]);
      return { summary, measured };
    },
    [projectId],
  );
  return (
    <Load state={state} loadingLabel="Loading what was found">
      {({ summary, measured }) => (
        <Overview
          projectId={projectId}
          summary={summary}
          measured={measured}
          reload={state.status === 'ready' ? state.reload : () => undefined}
        />
      )}
    </Load>
  );
}

function Overview(props: {
  projectId: string;
  summary: Summary;
  measured: Measurement | null;
  reload: () => void;
}) {
  const { projectId, summary, measured, reload } = props;
  const [round, setRound] = useState(0);
  const refresh = useCallback(() => {
    reload();
    setRound((now) => now + 1);
  }, [reload]);
  const { run, active, problem, start, tell } = useRun(summary.run, refresh);
  const check = () =>
    start(() =>
      unwrap(engine.POST('/api/v1/curation/privacy/checks', { body: { project_id: projectId } })),
    );
  const checked = summary.checked + summary.outdated;

  return (
    <div className="nx-stack">
      <Card
        title="Personal data and secrets"
        actions={
          <>
            <Link to={pathTo('/privacy/rules', projectId)}>Rules</Link>
            <Link to={pathTo('/privacy/sample', projectId)}>Sample check</Link>
            <Link to={pathTo('/privacy/originals', projectId)}>Originals</Link>
            <Button variant="primary" icon="search" busy={active} onClick={() => void check()}>
              {checked === 0 ? 'Check all documents' : 'Check new documents'}
            </Button>
          </>
        }
      >
        <RunNotice
          run={run}
          problem={problem}
          label="Looking for personal data and secrets"
          onTell={(what) => void tell(what)}
        />
        {checked === 0 ? (
          <EmptyState title="No document was checked yet">
            Every later step works with redacted text only. Start the check to see what the rules
            find.
          </EmptyState>
        ) : (
          <>
            <KeyValueList
              items={[
                { label: 'Documents checked', value: formatNumber(summary.checked) },
                { label: 'On hold', value: formatNumber(summary.held) },
                { label: 'Redacted', value: formatNumber(summary.redacted + summary.released) },
                { label: 'Nothing found', value: formatNumber(summary.nothing_found) },
              ]}
            />
            <Honest projectId={projectId} measured={measured} />
            {summary.outdated > 0 && (
              <Notice
                tone="warn"
                title={`${plural(summary.outdated, 'document was', 'documents were')} only checked with older rules.`}
              >
                Check them again to see what the rules of today find.
              </Notice>
            )}
            {summary.unchecked_languages.length > 0 && (
              <Notice
                tone="warn"
                title={`Not fully checked: ${listOf(
                  summary.unchecked_languages.map(
                    (row) => `${row.title} (${plural(row.documents, 'document', 'documents')})`,
                  ),
                )}`}
              >
                In these languages the app does not find names, street addresses, dates of birth,
                identity numbers and passwords. Your own word lists and patterns still work.
              </Notice>
            )}
          </>
        )}
      </Card>
      {summary.by_type.length > 0 && <Types rows={summary.by_type} />}
      {checked > 0 && (
        <Documents
          key={round}
          projectId={projectId}
          types={summary.by_type}
          first={summary.held > 0 ? 'held' : 'all'}
        />
      )}
    </div>
  );
}

/** The number that matters: how much the rules miss. */
function Honest(props: { projectId: string; measured: Measurement | null }) {
  const { projectId, measured } = props;
  const link = <Link to={pathTo('/privacy/sample', projectId)}>Open the sample check</Link>;
  if (measured === null) {
    return (
      <Notice tone="info" title="How much is missed in your documents: not measured." action={link}>
        No tool finds all personal data. Mark a few documents by hand to get the number.
      </Notice>
    );
  }
  const all = measured.results.filter((row) => row.language === null);
  const marked = all.reduce((sum, row) => sum + row.marked, 0);
  const found = all.reduce((sum, row) => sum + row.found, 0);
  if (marked === 0) {
    return (
      <Notice
        tone="info"
        title="Your sample holds no personal data, so it says nothing."
        action={link}
      >
        Mark more documents to measure how much is missed.
      </Notice>
    );
  }
  return (
    <Notice
      tone={found < marked ? 'warn' : 'info'}
      title={`In your sample, the rules found ${formatNumber(found)} of ${formatNumber(marked)} values (${formatShare(found / marked)}).`}
      action={link}
    >
      {measured.outdated && 'The rules changed since then. Measure again. '}
      No tool finds all personal data. Expect that a similar share is missed in the other documents.
    </Notice>
  );
}

function Types({ rows }: { rows: Schemas['PrivacyTypeCount'][] }) {
  const columns: Array<Column<Schemas['PrivacyTypeCount']>> = [
    { id: 'title', header: 'Type', cell: (row) => row.title, minWidth: 14, grow: 3 },
    {
      id: 'values',
      header: 'Values',
      cell: (row) => formatNumber(row.values),
      sortValue: (row) => row.values,
      align: 'end',
    },
    {
      id: 'documents',
      header: 'Documents',
      cell: (row) => formatNumber(row.documents),
      sortValue: (row) => row.documents,
      align: 'end',
    },
  ];
  return (
    <Card title="What was found">
      <DataTable
        label="Finds by type"
        columns={columns}
        rows={rows}
        rowId={(row) => row.type}
        layout="fit"
      />
    </Card>
  );
}

function Documents(props: {
  projectId: string;
  types: Schemas['PrivacyTypeCount'][];
  first: StatusFilter;
}) {
  const { projectId, types, first } = props;
  const navigate = useNavigate();
  const [status, setStatus] = useState<StatusFilter>(first);
  const [type, setType] = useState('all');
  const rows = useCursorRows<CheckedDocument>(
    ({ cursor, limit, signal }) =>
      asPage(
        unwrap(
          engine.GET('/api/v1/curation/privacy/documents', {
            params: {
              query: {
                project_id: projectId,
                limit,
                ...(cursor ? { cursor } : {}),
                ...(status === 'all' ? {} : { status }),
                ...(type === 'all' ? {} : { type }),
              },
            },
            signal,
          }),
        ),
      ),
    [projectId, status, type],
    50,
  );
  const columns: Array<Column<CheckedDocument>> = [
    { id: 'name', header: 'Name', cell: (row) => row.name, minWidth: 14, grow: 3 },
    {
      id: 'status',
      header: 'State',
      cell: (row) => <DocumentStatus document={row} />,
      minWidth: 18,
    },
    {
      id: 'reasons',
      header: 'Held because of',
      cell: (row) => listOf(row.hold_reason_titles) || 'not on hold',
      grow: 2,
    },
    {
      id: 'found',
      header: 'Found',
      cell: (row) => formatNumber(row.counts.reduce((sum, count) => sum + count.values, 0)),
      align: 'end',
      minWidth: 6,
    },
  ];
  return (
    <Card title="Documents">
      <Toolbar label="Filters">
        <SelectField<StatusFilter>
          label="State"
          value={status}
          onChange={setStatus}
          options={STATUS_OPTIONS}
        />
        <SelectField
          label="Type"
          value={type}
          onChange={setType}
          options={[
            { value: 'all', label: 'All types' },
            ...types.map((row) => ({ value: row.type, label: row.title })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Checked documents"
        columns={columns}
        rows={rows}
        rowId={(row) => row.document_id}
        onOpenRow={(row) => navigate(pathTo(`/privacy/documents/${row.document_id}`, projectId))}
        whenEmpty={
          <EmptyState
            title={status === 'held' ? 'No document is on hold' : 'No document matches'}
          />
        }
      />
    </Card>
  );
}

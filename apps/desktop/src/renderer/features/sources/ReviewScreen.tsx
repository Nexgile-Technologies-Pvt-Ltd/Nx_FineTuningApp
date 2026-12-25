import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatNumber,
  formatShare,
  Load,
  Notice,
  NumberField,
  PageHeader,
  parseNumber,
  plural,
  SelectField,
  Toolbar,
  useCursorRows,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { documentsWords, GroupDecisions } from './GroupDecisions';
import { NoProject, projectOf } from './project';
import { asPage, loadSources } from './requests';
import { type Document, reviewAddress } from './review';

type Queue = Schemas['ReviewQueue'];
type Group = Schemas['ReviewGroup'];

const LOOK_EVERY_MS = 1000;

/** Documents that no model uses until a person has decided about them (SRC-9). */
export function ReviewScreen(props: ScreenProps) {
  const projectId = projectOf(props);
  if (!projectId) return <NoProject />;
  return <Review projectId={projectId} code={props.query.get('code') ?? ''} />;
}

function Review({ projectId, code }: { projectId: string; code: string }) {
  const [message, setMessage] = useState<string | null>(null);
  const [settingLimit, setSettingLimit] = useState(false);
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/review', {
          params: { query: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  const reloadNow = state.reload;
  const reload = useCallback(() => reloadNow(), [reloadNow]);
  const reading = state.status === 'ready' ? state.data.reading : 0;
  useEffect(() => {
    if (reading === 0) return undefined;
    const timer = setInterval(reload, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [reading, reload]);

  function onDone(words: string) {
    setMessage(words);
    reload();
  }

  return (
    <div className="nx-stack">
      <PageHeader title="Documents to check">
        The app is not sure about the text of these documents. No training pair is made from them
        until you decide.
      </PageHeader>
      {message && (
        <Notice
          tone="good"
          title={message}
          action={
            <Button size="small" onClick={() => setMessage(null)}>
              Close
            </Button>
          }
        />
      )}
      <Load state={state} loadingLabel="Counting the documents that wait">
        {(queue) => (
          <>
            <Summary queue={queue} projectId={projectId} onLimit={() => setSettingLimit(true)} />
            {queue.waiting === 0 ? (
              <NothingWaits queue={queue} projectId={projectId} />
            ) : (
              <>
                <Groups queue={queue} projectId={projectId} onDone={onDone} />
                <Waiting
                  key={projectId}
                  queue={queue}
                  projectId={projectId}
                  code={code}
                  onDone={onDone}
                />
              </>
            )}
            <Dialog
              open={settingLimit}
              title="Change the limit for confidence"
              onClose={() => setSettingLimit(false)}
            >
              <LimitForm
                projectId={projectId}
                limit={queue.limit}
                onCancel={() => setSettingLimit(false)}
                onSaved={(after) => {
                  setSettingLimit(false);
                  onDone(
                    `The limit is ${formatShare(after.limit)} now. ${documentsWords(after.waiting)} ${after.waiting === 1 ? 'waits' : 'wait'}.`,
                  );
                }}
              />
            </Dialog>
          </>
        )}
      </Load>
    </div>
  );
}

/** How many wait, and what they hold up. */
function Summary(props: { queue: Queue; projectId: string; onLimit: () => void }) {
  const { queue, projectId, onLimit } = props;
  const { waiting, ready, reading, limit, lines } = queue;
  return (
    <Card
      title={`${documentsWords(waiting)} ${waiting === 1 ? 'waits' : 'wait'} for you`}
      actions={
        <Button size="small" icon="edit" onClick={onLimit}>
          Change the limit
        </Button>
      }
    >
      {waiting > 0 && (
        <p>
          {lines.length > 0
            ? `${plural(lines.length, 'model line goes', 'model lines go')} on without ${waiting === 1 ? 'it' : 'them'}: ${lines.join(', ')}. `
            : 'New training pairs are made without them. '}
          {`${documentsWords(ready)} of this project ${ready === 1 ? 'is' : 'are'} ready.`}
        </p>
      )}
      {reading > 0 && (
        <p>
          {`${documentsWords(reading)} ${reading === 1 ? 'is' : 'are'} read now. This page counts again by itself.`}{' '}
          <Link to={`/sources/documents?project=${encodeURIComponent(projectId)}`}>
            All documents
          </Link>
        </p>
      )}
      <p>
        {`A document waits when the app read it with a confidence below ${formatShare(limit)}, when it gave no confidence, or when it could not be read.`}
      </p>
    </Card>
  );
}

function NothingWaits({ queue, projectId }: { queue: Queue; projectId: string }) {
  const project = `project=${encodeURIComponent(projectId)}`;
  if (queue.ready === 0 && queue.reading === 0) {
    return (
      <EmptyState
        title="No documents yet"
        action={<Link to={`/sources?${project}`}>Connect a source or add files</Link>}
      >
        Documents that the app could not read well wait here for you.
      </EmptyState>
    );
  }
  return (
    <EmptyState
      title="No document waits for you"
      action={<Link to={`/sources/documents?${project}`}>All documents</Link>}
    >
      Documents that the app could not read well wait here.
    </EmptyState>
  );
}

function Groups(props: { queue: Queue; projectId: string; onDone: (message: string) => void }) {
  const { queue, projectId, onDone } = props;
  const columns: Array<Column<Group>> = [
    { id: 'title', header: 'Why they wait', cell: (row) => row.title, grow: 2 },
    {
      id: 'count',
      header: 'Documents',
      cell: (row) => formatNumber(row.count),
      align: 'end',
      minWidth: 6,
    },
    {
      id: 'decide',
      header: 'For all of them',
      cell: (row) => (
        <GroupDecisions
          projectId={projectId}
          about={{ code: row.code }}
          count={row.count}
          which={`in “${row.title}”`}
          canAccept={row.can_accept}
          asOf={queue.as_of}
          onDone={onDone}
        />
      ),
      minWidth: 18,
      grow: 2,
    },
  ];
  return (
    <DataTable
      label="Why documents wait"
      columns={columns}
      rows={queue.groups}
      rowId={(row) => row.code}
      layout="fit"
    />
  );
}

const DOCUMENT_COLUMNS: Array<Column<Document>> = [
  {
    id: 'name',
    header: 'Name',
    cell: (row) => <span title={row.path}>{row.name}</span>,
    minWidth: 14,
    grow: 2,
  },
  { id: 'reason', header: 'Why it waits', cell: (row) => row.state_reason, minWidth: 18, grow: 3 },
  { id: 'folder', header: 'Folder', cell: (row) => row.folder || 'Top folder' },
  { id: 'source', header: 'Source', cell: (row) => row.source_name },
];

function Waiting(props: {
  queue: Queue;
  projectId: string;
  code: string;
  onDone: (message: string) => void;
}) {
  const { queue, projectId, onDone } = props;
  const navigate = useNavigate();
  const [, setQuery] = useSearchParams();
  const [sourceId, setSourceId] = useState('all');
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  // The last document of a group may just have been decided. Then all are shown.
  const code = queue.groups.some((group) => group.code === props.code) ? props.code : '';
  const sources = useRequest((signal) => loadSources(projectId, signal), [projectId]);
  // The queue counts again while documents are read. These rows are as old as their first page.
  const seenAt = useRef(queue.as_of);
  const rows = useCursorRows<Document>(
    ({ cursor, limit, signal }) => {
      if (!cursor) seenAt.current = queue.as_of;
      return asPage(
        unwrap(
          engine.GET('/api/v1/sources/review/documents', {
            params: {
              query: {
                project_id: projectId,
                limit,
                ...(cursor ? { cursor } : {}),
                ...(code ? { code } : {}),
                ...(sourceId === 'all' ? {} : { source_id: sourceId }),
              },
            },
            signal,
          }),
        ),
      );
    },
    // The number that waits changes with each decision, also with those of other people.
    [projectId, code, sourceId, queue.waiting],
  );
  const choose = <T,>(set: (value: T) => void) => {
    return (value: T) => {
      setSelected(new Set());
      set(value);
    };
  };
  const group = queue.groups.find((one) => one.code === code);
  const chosen = Array.from({ length: rows.count }, (_, index) => rows.at(index)).filter(
    (row): row is Document => row !== undefined && selected.has(row.id),
  );
  return (
    <>
      <Toolbar label="Filters">
        <SelectField
          label="Why they wait"
          value={code}
          onChange={choose((value: string) =>
            setQuery((old) => {
              const next = new URLSearchParams(old);
              if (value) next.set('code', value);
              else next.delete('code');
              return next;
            }),
          )}
          options={[
            { value: '', label: 'Every reason' },
            ...queue.groups.map((group) => ({ value: group.code, label: group.title })),
          ]}
        />
        <SelectField
          label="Source"
          value={sourceId}
          onChange={choose(setSourceId)}
          options={[
            { value: 'all', label: 'All sources' },
            ...(sources.status === 'ready' ? sources.data.items : []).map((source) => ({
              value: source.id,
              label: source.name,
            })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Documents that wait"
        columns={DOCUMENT_COLUMNS}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={(row) => void navigate(reviewAddress(row, code))}
        selected={selected}
        onSelectedChange={setSelected}
        selectionActions={
          chosen.length > 0 && (
            <GroupDecisions
              projectId={projectId}
              about={{ document_ids: chosen.map((row) => row.id) }}
              count={chosen.length}
              which="that you chose"
              canAccept={group ? group.can_accept : chosen.every((row) => row.page_count !== null)}
              asOf={seenAt.current}
              onDone={(message) => {
                setSelected(new Set());
                onDone(message);
              }}
            />
          )
        }
        whenEmpty={
          <EmptyState
            title="No document matches"
            action={<Button onClick={() => setSourceId('all')}>Show all sources</Button>}
          />
        }
      />
    </>
  );
}

function LimitForm(props: {
  projectId: string;
  limit: number;
  onSaved: (queue: Queue) => void;
  onCancel: () => void;
}) {
  const { projectId, limit, onSaved, onCancel } = props;
  const share = (text: string) => {
    const number = parseNumber(text);
    return number !== null && number >= 0 && number <= 100 ? number / 100 : null;
  };
  const form = useForm({
    initial: { limit: String(Math.round(limit * 1000) / 10) },
    validate: (values) => ({
      limit: share(values.limit) === null ? 'Write a number from 0 to 100.' : null,
    }),
    onSubmit: async (values) => {
      const saved = await unwrap(
        engine.PUT('/api/v1/sources/review/limit', {
          body: { project_id: projectId, limit: share(values.limit) ?? limit },
        }),
      );
      onSaved(saved);
    },
  });
  return (
    <Form form={form} submitLabel="Save the limit" onCancel={onCancel}>
      <NumberField
        label="A person looks at a document when its confidence is below"
        hint="It counts at once for this project, also for documents that are ready. What a person accepted or corrected stays as it is."
        unit="%"
        {...form.field('limit')}
      />
    </Form>
  );
}

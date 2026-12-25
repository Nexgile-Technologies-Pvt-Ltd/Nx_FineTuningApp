/** The open questions and the decisions of a project, and which steps ask for one. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatDateTime,
  Load,
  PageHeader,
  SelectField,
  StatusLabel,
  Toolbar,
  useCursorRows,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { ReasonDialog } from './ReasonDialog';
import { TicketSettings } from './TicketSettings';
import { WhoDecides } from './WhoDecides';
import { GATE_KINDS, type GateKind, GateStateLabel, gateKindWords } from './words';

type Gate = Schemas['GateSummary'];
type State = Gate['state'];
type Setting = Schemas['GateSettingView'];

const columns: ReadonlyArray<Column<Gate>> = [
  { id: 'title', header: 'Step', cell: (row) => row.title, minWidth: 16, grow: 3 },
  { id: 'kind', header: 'Kind', cell: (row) => gateKindWords(row.kind), minWidth: 13 },
  { id: 'state', header: 'State', cell: (row) => <GateStateLabel gate={row} />, minWidth: 13 },
  {
    id: 'decided',
    header: 'Decided by',
    cell: (row) => row.decision?.decided_by ?? 'Nobody yet',
  },
  {
    id: 'opened',
    header: 'Asked',
    cell: (row) => formatDateTime(row.opened_at),
    minWidth: 12,
  },
];

const STATES: ReadonlyArray<{ value: State | 'all'; label: string }> = [
  { value: 'all', label: 'All states' },
  { value: 'open', label: 'Waits for a decision' },
  { value: 'approved', label: 'Approved' },
  { value: 'refused', label: 'Refused' },
  { value: 'withdrawn', label: 'Withdrawn' },
];

export function GatesScreen({ projectId }: ScreenProps) {
  const [state, setState] = useState<State | 'all'>('all');
  const [kind, setKind] = useState<GateKind | 'all'>('all');
  const navigate = useNavigate();
  const rows = useCursorRows<Gate>(
    async ({ cursor, limit, signal }) => {
      const query = {
        cursor,
        limit,
        ...(projectId ? { project_id: projectId } : {}),
        ...(state === 'all' ? {} : { state: [state] }),
        ...(kind === 'all' ? {} : { kind: [kind] }),
      };
      const page = await unwrap(
        engine.GET('/api/v1/registry/gates', { params: { query }, signal }),
      );
      return { items: page.items, nextCursor: page.next_cursor ?? null };
    },
    [projectId, state, kind],
  );
  return (
    <div className="nx-stack">
      <PageHeader title="Decisions">
        Important steps wait here until a person has looked at the evidence and decided, with a
        reason.
      </PageHeader>
      <Toolbar label="Filters">
        <SelectField<State | 'all'>
          label="State"
          value={state}
          onChange={setState}
          options={STATES}
        />
        <SelectField<GateKind | 'all'>
          label="Kind"
          value={kind}
          onChange={setKind}
          options={[
            { value: 'all', label: 'All kinds' },
            ...GATE_KINDS.map((value) => ({ value, label: gateKindWords(value) })),
          ]}
        />
      </Toolbar>
      <DataTable
        label="Decisions"
        columns={columns}
        rows={rows}
        rowId={(row) => row.id}
        onOpenRow={(row) => navigate(`/registry/gates/${row.id}`)}
        whenEmpty={
          state === 'all' && kind === 'all' ? (
            <EmptyState title="No decisions yet">
              The first one appears here when you release a model version or another important step
              waits for you.
            </EmptyState>
          ) : (
            <EmptyState
              title="No decision matches"
              action={
                <Button
                  onClick={() => {
                    setState('all');
                    setKind('all');
                  }}
                >
                  Clear the filters
                </Button>
              }
            />
          )
        }
      />
      {projectId && (
        <>
          <Settings projectId={projectId} />
          <WhoDecides key={`who ${projectId}`} projectId={projectId} />
          <TicketSettings key={`tickets ${projectId}`} projectId={projectId} />
        </>
      )}
    </div>
  );
}

function Settings({ projectId }: { projectId: string }) {
  const settings = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/projects/{project_id}/gates', {
          params: { path: { project_id: projectId } },
          signal,
        }),
      ),
    [projectId],
  );
  return (
    <Card title="Which steps ask for a decision in this project">
      <Load state={settings} loadingLabel="Loading the settings">
        {(loaded) => <SettingsTable projectId={projectId} loaded={loaded} />}
      </Load>
    </Card>
  );
}

function SettingsTable({ projectId, loaded }: { projectId: string; loaded: readonly Setting[] }) {
  const [settings, setSettings] = useState(loaded);
  const [chosen, setChosen] = useState<Setting | null>(null);
  const [people, setPeople] = useState<Setting | null>(null);
  const isTeam = settings.some((it) => it.can_ask_two);

  async function save(kind: GateKind, body: Schemas['GateSettingRequest']) {
    const changed = await unwrap(
      engine.PUT('/api/v1/registry/projects/{project_id}/gates/{kind}', {
        params: { path: { project_id: projectId, kind } },
        body,
      }),
    );
    setSettings((all) => all.map((one) => (one.kind === changed.kind ? changed : one)));
  }

  const columns: ReadonlyArray<Column<Setting>> = [
    { id: 'kind', header: 'Step', cell: (row) => gateKindWords(row.kind), minWidth: 14 },
    {
      id: 'state',
      header: 'Asks for a decision',
      cell: (row) =>
        row.is_on ? (
          <StatusLabel tone="good">On</StatusLabel>
        ) : (
          <StatusLabel tone="warn">Off</StatusLabel>
        ),
    },
    ...(isTeam
      ? [
          {
            id: 'people',
            header: 'Who has to approve',
            cell: (row: Setting) =>
              row.approvals_needed > 1 ? 'Two other people' : 'One other person',
            minWidth: 11,
          },
        ]
      : []),
    {
      id: 'why',
      header: 'Last change',
      cell: (row) => {
        if (!row.is_used) return 'Nothing asks for this one yet. It is ready for a later release.';
        if (!row.changed_at) return 'Never changed';
        return `${row.reason} (${row.changed_by}, ${formatDateTime(row.changed_at)})`;
      },
      minWidth: 18,
      grow: 3,
    },
    {
      id: 'change',
      header: 'Change',
      cell: (row) => (
        <span className="registry-buttons">
          {row.can_be_off && (
            <Button
              size="small"
              aria-label={`Turn ${row.is_on ? 'off' : 'on'}: ${gateKindWords(row.kind)}`}
              onClick={() => setChosen(row)}
            >
              {row.is_on ? 'Turn off' : 'Turn on'}
            </Button>
          )}
          {row.can_ask_two && (
            <Button
              size="small"
              aria-label={`${askWords(row)}: ${gateKindWords(row.kind)}`}
              onClick={() => setPeople(row)}
            >
              {askWords(row)}
            </Button>
          )}
        </span>
      ),
      minWidth: 9,
    },
  ];
  return (
    <>
      <DataTable
        label="Steps that ask for a decision"
        layout="fit"
        columns={columns}
        rows={settings}
        rowId={(row) => row.kind}
      />
      {chosen && (
        <ReasonDialog
          title={`Turn ${chosen.is_on ? 'off' : 'on'}: ${gateKindWords(chosen.kind)}`}
          submitLabel={chosen.is_on ? 'Turn off' : 'Turn on'}
          onSubmit={async (reason) => {
            await save(chosen.kind, { is_on: !chosen.is_on, reason });
            setChosen(null);
          }}
          onClose={() => setChosen(null)}
        >
          {chosen.is_on ? (
            <p>
              The step then goes on without a question, and the record says that nobody was asked. A
              step with problems still waits for a person.
            </p>
          ) : (
            <p>The next step of this kind waits until somebody has decided.</p>
          )}
        </ReasonDialog>
      )}
      {people && (
        <ReasonDialog
          title={`${askWords(people)}: ${gateKindWords(people.kind)}`}
          submitLabel={askWords(people)}
          onSubmit={async (reason) => {
            const approvals_needed = people.approvals_needed > 1 ? 1 : 2;
            await save(people.kind, { is_on: people.is_on, approvals_needed, reason });
            setPeople(null);
          }}
          onClose={() => setPeople(null)}
        >
          <p>
            {people.approvals_needed > 1
              ? 'From now on one approval is enough, also for questions that are open now.'
              : 'From now on two people have to approve, also for questions that are open now. Neither of them can have built it.'}
          </p>
        </ReasonDialog>
      )}
    </>
  );
}

const askWords = (setting: Setting) =>
  setting.approvals_needed > 1 ? 'Ask one person' : 'Ask two people';

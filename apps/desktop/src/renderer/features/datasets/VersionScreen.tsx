/** One dataset version: its state, what can be done with it, and its rows. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  ConfirmDialog,
  ErrorState,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  plural,
  Tabs,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useAction, type Version, type VersionDetails } from './api';
import { AudienceTab } from './AudienceTab';
import { CheckTab } from './CheckTab';
import { CopiesTab } from './CopiesTab';
import './datasets.css';
import { FilesTab } from './FilesTab';
import { SIDE, SIDES, VersionState, versionName } from './labels';
import { type MadeKind, MakeTab } from './MakeTab';
import { MixTab } from './MixTab';
import { ReviewTab } from './ReviewTab';
import { RowsTab } from './RowsTab';
import { SplitTab } from './SplitTab';
import { TokensTab } from './TokensTab';

const TABS = [
  'rows',
  'mix',
  'make',
  'files',
  'check',
  'copies',
  'review',
  'split',
  'tokens',
  'audience',
] as const;
type TabId = (typeof TABS)[number];

function facts(version: Version) {
  const teachers = version.teachers.map((teacher) => teacher.model_id);
  return [
    { label: 'State', value: <VersionState state={version.state} /> },
    { label: 'Rows', value: formatNumber(version.row_count) },
    ...SIDES.map((side) => ({
      label: SIDE[side],
      value: formatNumber(version.rows_by_split[side] ?? 0),
    })),
    { label: 'Made-up rows', value: formatNumber(version.synthetic_count) },
    ...(version.synthetic_in_test > 0
      ? [{ label: 'Of these in the test data', value: formatNumber(version.synthetic_in_test) }]
      : []),
    { label: 'Teacher', value: teachers.length > 0 ? teachers.join(', ') : 'none' },
    { label: 'Created', value: formatDateTime(version.created_at) },
    ...(version.frozen_at
      ? [
          {
            label: 'Frozen',
            value: `${formatDateTime(version.frozen_at)} by ${version.frozen_by ?? 'a user'}`,
          },
          { label: 'Digest', value: <code className="ds-digest">{version.digest}</code> },
        ]
      : []),
  ];
}

function Details(props: {
  details: VersionDetails;
  reload: () => void;
  /** The part and the row that a link names. */
  part: string | null;
  row: string | null;
}) {
  const { details, reload } = props;
  const { version, blockers, uses } = details;
  const navigate = useNavigate();
  const [tab, setTab] = useState<TabId>(TABS.find((it) => it === props.part) ?? 'rows');
  const [make, setMake] = useState<MadeKind>('pairs');
  const [rejected, setRejected] = useState(false);
  const [asking, setAsking] = useState<'freeze' | 'delete' | null>(null);
  const [twin, setTwin] = useState<Version | null>(null);
  const [forTesting, setForTesting] = useState(0);
  const draftAction = useAction();
  const path = { params: { path: { version_id: version.id } } };
  const [blocker] = blockers;
  const showRejected = () => {
    setRejected(true);
    setTab('rows');
  };

  const actions = (
    <>
      {version.parent_version_id && (
        <Button
          onClick={() =>
            void navigate(`/datasets/compare?old=${version.parent_version_id}&new=${version.id}`)
          }
        >
          Compare with the version before
        </Button>
      )}
      <Button
        icon="trash"
        blockedReason={
          uses.length > 0 ? `In use by ${uses.map((use) => use.name).join(', ')}.` : null
        }
        onClick={() => setAsking('delete')}
      >
        Delete version
      </Button>
      {version.state === 'draft' ? (
        <Button
          variant="primary"
          blockedReason={blocker ? `${blocker.detail} ${blocker.next_step}` : null}
          onClick={() => setAsking('freeze')}
        >
          Freeze version
        </Button>
      ) : (
        <Button
          variant="primary"
          icon="edit"
          busy={draftAction.busy}
          onClick={() =>
            void draftAction.run(async () => {
              const next = await unwrap(
                engine.POST('/api/v1/datasets/versions', {
                  body: { project_id: version.project_id, parent_version_id: version.id },
                }),
              );
              await navigate(`/datasets/versions/${next.id}`);
            })
          }
        >
          Start a new draft
        </Button>
      )}
    </>
  );

  return (
    <div className="nx-stack">
      <PageHeader
        title={`${version.dataset_name}, version ${version.number}`}
        trail={
          <Link to={version.line_id ? `/datasets?line=${version.line_id}` : '/datasets'}>
            Datasets
          </Link>
        }
        actions={actions}
      >
        {version.state === 'draft'
          ? 'This version is a draft. Rows can still be added and changed.'
          : 'This version is frozen. It never changes, so a model can always be traced back to it.'}
      </PageHeader>
      {draftAction.problem && <ErrorState problem={draftAction.problem} compact />}
      {forTesting > 0 && (
        <Notice
          tone="warn"
          title={`${plural(forTesting, 'row was', 'rows were')} left out, because the conversation is for testing`}
          action={
            <Button size="small" onClick={showRejected}>
              Show the rows left out
            </Button>
          }
        >
          They ask nearly the same as conversations of an agent that will test the model. Each one
          is used once.
        </Notice>
      )}
      {twin && (
        <Notice
          tone="info"
          title={`${versionName(twin)} already has exactly these rows`}
          action={
            <Button size="small" onClick={() => void navigate(`/datasets/versions/${twin.id}`)}>
              Open that version
            </Button>
          }
        >
          This one stays a draft.
        </Notice>
      )}
      <Card>
        <KeyValueList items={facts(version)} />
        {uses.length > 0 && (
          <p>
            Used by {uses.map((use) => use.name).join(', ')}.{' '}
            <Link to={`/registry/trace?kind=dataset_version&id=${version.id}&direction=forward`}>
              Show every model that learned from this version
            </Link>
          </p>
        )}
      </Card>
      <Tabs<TabId>
        label="Parts of this version"
        active={tab}
        onChange={(next) => {
          setRejected(false);
          setTab(next);
        }}
        tabs={[
          { id: 'rows', label: 'Rows', note: formatNumber(version.row_count) },
          { id: 'mix', label: 'Categories' },
          { id: 'make', label: 'Make rows' },
          { id: 'files', label: 'Import and export' },
          { id: 'check', label: 'Checks' },
          { id: 'copies', label: 'Copies' },
          { id: 'review', label: 'Review' },
          {
            id: 'split',
            label: 'Split and overlap',
            ...(details.overlap.open > 0 && { note: `${formatNumber(details.overlap.open)} open` }),
          },
          { id: 'tokens', label: 'Tokens' },
          { id: 'audience', label: 'Audience' },
        ]}
      >
        {tab === 'rows' && (
          <RowsTab
            key={String(rejected)}
            details={details}
            onlyRejected={rejected}
            firstOpen={props.row}
            onChanged={reload}
          />
        )}
        {tab === 'mix' && (
          <MixTab
            details={details}
            onChanged={reload}
            onMake={(kind) => {
              setMake(kind);
              setTab('make');
            }}
          />
        )}
        {tab === 'make' && (
          <MakeTab
            details={details}
            first={make}
            onChanged={reload}
            onShowMix={() => setTab('mix')}
          />
        )}
        {tab === 'files' && <FilesTab details={details} onChanged={reload} />}
        {tab === 'check' && (
          <CheckTab details={details} onChanged={reload} onShowRejected={showRejected} />
        )}
        {tab === 'copies' && <CopiesTab details={details} onChanged={reload} />}
        {tab === 'review' && <ReviewTab details={details} onShowRejected={showRejected} />}
        {tab === 'split' && <SplitTab details={details} onChanged={reload} />}
        {tab === 'tokens' && <TokensTab version={version} />}
        {tab === 'audience' && <AudienceTab version={version} onChanged={reload} />}
      </Tabs>
      <ConfirmDialog
        open={asking === 'freeze'}
        title={`Freeze ${versionName(version)}?`}
        confirmLabel="Freeze version"
        onClose={() => setAsking(null)}
        onConfirm={async () => {
          const result = await unwrap(
            engine.POST('/api/v1/datasets/versions/{version_id}/freeze', path),
          );
          setTwin(result.already_there ? result.version : null);
          setForTesting(result.left_out_for_testing);
          reload();
        }}
      >
        <p>
          A frozen version can never be changed again. You can start a new draft from it at any
          time.
        </p>
      </ConfirmDialog>
      <ConfirmDialog
        open={asking === 'delete'}
        danger
        title={`Delete ${versionName(version)}?`}
        confirmLabel="Delete for good"
        onClose={() => setAsking(null)}
        onConfirm={async () => {
          await unwrap(engine.DELETE('/api/v1/datasets/versions/{version_id}', path));
          await navigate('/datasets');
        }}
      >
        <p>
          Its {formatNumber(version.row_count)} rows are deleted, unless another version has them
          too. Your documents stay.
        </p>
      </ConfirmDialog>
    </div>
  );
}

export function VersionScreen({ params, query }: ScreenProps) {
  const id = params.id ?? '';
  const details = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/datasets/versions/{version_id}', {
          params: { path: { version_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <Load state={details} loadingLabel="Loading the dataset version">
      {(data) => (
        <Details
          key={`${data.version.id} ${query}`}
          part={query.get('part')}
          row={query.get('row')}
          details={data}
          reload={() => details.status === 'ready' && details.reload()}
        />
      )}
    </Load>
  );
}

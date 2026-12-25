/** One model version: what it is made of, its scores, its signature and its history. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatBytes,
  formatDateTime,
  formatNumber,
  KeyValueList,
  Load,
  Notice,
  PageHeader,
  type Problem,
  ErrorState,
  Refusal,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { Chart, ChartServicesProvider } from '@nexgile/ui/charts';
import { Fragment, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useFirstOpenPath } from '../../app/open-paths';
import { attachChart, EvidenceCard, loadEvidence } from './Evidence';
import { DecisionFacts } from './GateScreen';
import { ReasonDialog } from './ReasonDialog';
import { newestScores, scoreChart } from './scoreChart';
import { tracePath } from './TraceScreen';
import {
  againstWords,
  Digest,
  methodWords,
  originWords,
  type Score,
  scoreWords,
  statusWords,
  type VersionDetail,
  VersionState,
} from './words';

export function VersionScreen({ params }: ScreenProps) {
  const id = params.id ?? '';
  const version = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/versions/{version_id}', {
          params: { path: { version_id: id } },
          signal,
        }),
      ),
    [id],
  );
  return (
    <Load state={version} loadingLabel="Loading the version">
      {(loaded) => <Version key={loaded.id} loaded={loaded} />}
    </Load>
  );
}

type Open = 'retire' | 'reopen' | 'sign' | 'accept' | 'end' | 'hold' | 'let answer' | null;

function Version({ loaded }: { loaded: VersionDetail }) {
  const [version, setVersion] = useState(loaded);
  const [open, setOpen] = useState<Open>(null);
  const [checking, setChecking] = useState(false);
  const [problem, setProblem] = useState<Problem>();
  const path = { version_id: version.id };
  const close = () => setOpen(null);
  const navigate = useNavigate();
  const firstOpen = useFirstOpenPath();
  const chat = firstOpen('/serving/chat');
  const publish = firstOpen('/publishing/versions/:id');
  const builds = firstOpen('/serving/builds/:versionId');
  const release = version.decisions.find((it) => it.is_valid);
  const evidence = useRequest((signal) => loadEvidence(version.id, signal), [version.id]);

  /** Every change answers with the version as it is now. */
  function show(changed: VersionDetail) {
    setVersion(changed);
    setOpen(null);
    evidence.reload();
  }

  async function changeStatus(status: 'candidate' | 'retired', reason: string) {
    show(
      await unwrap(
        engine.POST('/api/v1/registry/versions/{version_id}/status', {
          params: { path },
          body: { status, reason, expected_revision: version.revision },
        }),
      ),
    );
  }

  async function changeHold(isHeld: boolean, reason: string) {
    show(
      await unwrap(
        engine.POST('/api/v1/registry/versions/{version_id}/hold', {
          params: { path },
          body: { is_held: isHeld, reason },
        }),
      ),
    );
  }

  async function checkFiles() {
    setChecking(true);
    setProblem(undefined);
    try {
      show(
        await unwrap(
          engine.POST('/api/v1/registry/versions/{version_id}/check', { params: { path } }),
        ),
      );
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setChecking(false);
    }
  }

  async function askRelease() {
    setProblem(undefined);
    try {
      const gate = await unwrap(
        engine.POST('/api/v1/registry/versions/{version_id}/release', { params: { path } }),
      );
      navigate(`/registry/gates/${gate.id}`);
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  const blocked = (status: 'candidate' | 'retired') => {
    const action = version.actions.find((it) => it.status === status);
    return action?.allowed ? null : `${action?.reason ?? ''} ${action?.next_step ?? ''}`.trim();
  };

  return (
    <div className="nx-stack">
      <PageHeader
        title={`${version.line_name}, ${version.name}`}
        trail={<Link to="/registry">Model versions</Link>}
        actions={
          <>
            <Link to={tracePath('version', version.id, 'backward')}>Trace to its sources</Link>
            <Link to={`/registry/versions/${version.id}/card`}>Model card</Link>
            {version.health !== 'deleted' && (
              <>
                <Link to={`/registry/versions/${version.id}/export`}>Export</Link>
                {publish && version.status !== 'retired' && (
                  <Link to={`/publishing/versions/${version.id}`}>
                    {version.origin === 'import' ? 'Where it came from' : 'Publish'}
                  </Link>
                )}
                {chat && version.status !== 'retired' && (
                  <Link to={`${chat}?version=${version.id}`}>Chat with this version</Link>
                )}
                {builds && version.status !== 'retired' && (
                  <Link to={`/serving/builds/${version.id}`}>Smaller builds</Link>
                )}
                <Button busy={checking} onClick={checkFiles}>
                  Check the files
                </Button>
              </>
            )}
            {version.traffic_percent > 0 && !version.held && (
              <Button onClick={() => setOpen('hold')}>Hold it back</Button>
            )}
            {version.status === 'retired' ? (
              <Button onClick={() => setOpen('reopen')}>Make it a candidate again</Button>
            ) : (
              <Button blockedReason={blocked('retired')} onClick={() => setOpen('retire')}>
                Retire version
              </Button>
            )}
          </>
        }
      >
        <VersionState version={version} />
      </PageHeader>
      {problem && <ErrorState problem={problem} compact />}
      <Warnings
        version={version}
        onSign={() => setOpen('sign')}
        onAccept={() => setOpen('accept')}
        onRelease={release ? undefined : askRelease}
        onLetAnswer={() => setOpen('let answer')}
      />
      <MadeOf version={version} />
      <Card title="Scores">
        {newestScores(version).length > 0 && (
          <ChartServicesProvider
            services={{
              attach: async (chart) => {
                await attachChart(version.id, chart);
                evidence.reload();
              },
            }}
          >
            <Chart chart={scoreChart} data={version} />
          </ChartServicesProvider>
        )}
        <Scores scores={version.scores} />
      </Card>
      <Release version={version} onEnd={() => setOpen('end')} />
      <EvidenceCard evidence={evidence} />
      <Files version={version} />
      <History version={version} />

      {open === 'retire' && (
        <ReasonDialog
          title={`Retire ${version.name}`}
          submitLabel="Retire version"
          onSubmit={(reason) => changeStatus('retired', reason)}
          onClose={close}
        >
          <p>
            A retired version takes no traffic. It stays here with its evidence, and it can become a
            candidate again.
          </p>
        </ReasonDialog>
      )}
      {open === 'reopen' && (
        <ReasonDialog
          title={`Make ${version.name} a candidate again`}
          submitLabel="Make it a candidate"
          onSubmit={(reason) => changeStatus('candidate', reason)}
          onClose={close}
        >
          <p>It takes no traffic until it passes the promotion gate again.</p>
        </ReasonDialog>
      )}
      {open === 'hold' && (
        <ReasonDialog
          title={`Hold ${version.name} back`}
          submitLabel="Hold it back"
          onSubmit={(reason) => changeHold(true, reason)}
          onClose={close}
        >
          <p>
            It gets no new requests from now on. The router sends them to the next model of its
            policy. Where there is none, requests are refused.
          </p>
        </ReasonDialog>
      )}
      {open === 'let answer' && (
        <ReasonDialog
          title={`Let ${version.name} answer again`}
          submitLabel="Let it answer again"
          onSubmit={(reason) => changeHold(false, reason)}
          onClose={close}
        >
          <p>Real users get its answers again, within some seconds.</p>
        </ReasonDialog>
      )}
      {open === 'end' && release && (
        <ReasonDialog
          title={`End the release of ${version.name}`}
          submitLabel="End the release"
          onSubmit={async (reason) => {
            await unwrap(
              engine.POST('/api/v1/registry/decisions/{decision_id}/end', {
                params: { path: { decision_id: release.id } },
                body: { reason },
              }),
            );
            show(
              await unwrap(
                engine.GET('/api/v1/registry/versions/{version_id}', { params: { path } }),
              ),
            );
          }}
          onClose={close}
        >
          <p>
            It is not loaded for real users any more, from its next start. A running server is not
            stopped here. The record of the decision stays.
          </p>
        </ReasonDialog>
      )}
      {open === 'sign' && (
        <ReasonDialog
          title={`Sign ${version.name}`}
          submitLabel="Sign version"
          onSubmit={async (reason) =>
            show(
              await unwrap(
                engine.POST('/api/v1/registry/versions/{version_id}/sign', {
                  params: { path },
                  body: { reason },
                }),
              ),
            )
          }
          onClose={close}
        >
          <p>
            Your signature says that these files are the ones that{' '}
            {version.origin === 'import' ? 'came with the import' : 'were made here'}. Any later
            change of a file is then found before the version is loaded.
          </p>
        </ReasonDialog>
      )}
      {open === 'accept' && (
        <ReasonDialog
          title={`Accept ${version.name} from outside`}
          submitLabel="Accept version"
          onSubmit={async (reason) =>
            show(
              await unwrap(
                engine.POST('/api/v1/registry/versions/{version_id}/accept', {
                  params: { path },
                  body: { reason },
                }),
              ),
            )
          }
          onClose={close}
        >
          <Notice tone="warn" title="The app cannot tell who made this version">
            It came without a signature that you trust. Accept it only when you know where it came
            from. It stays marked as “not signed by you”.
          </Notice>
        </ReasonDialog>
      )}
    </div>
  );
}

function Warnings(props: {
  version: VersionDetail;
  onSign: () => void;
  onAccept: () => void;
  onRelease: (() => Promise<void>) | undefined;
  onLetAnswer: () => void;
}) {
  const { version, onSign, onAccept, onRelease, onLetAnswer } = props;
  const { signature } = version;
  const canAsk =
    onRelease &&
    version.health === 'ok' &&
    signature.state === 'signed' &&
    version.status !== 'retired';
  return (
    <>
      {version.health === 'damaged' && (
        <Refusal
          title={`${version.name} is damaged, so it cannot be loaded`}
          rule="Every file must be there, exactly as it was registered."
          because={version.health_reason}
          nextStep="Restore the file from a backup or import it again. Then choose “Check the files”."
        />
      )}
      {version.health === 'deleted' && (
        <Notice tone="info" title={`The files of ${version.name} were deleted`}>
          {version.health_reason} It can never be loaded again. Its scores, its decisions and where
          it came from stay here.
        </Notice>
      )}
      {signature.state === 'waiting_for_key' && (
        <Refusal
          title="You have not confirmed who signed this version"
          rule="A version from another workspace needs a key that you trust."
          because={
            <>
              It was signed with the key <code>{signature.fingerprint}</code>.
            </>
          }
          nextStep="Compare this key with its owner, for example on the phone. Then confirm it."
          action={<Link to="/registry/keys">Open the signing keys</Link>}
        />
      )}
      {signature.state === 'not_signed_yet' && (
        <Refusal
          title={`${version.name} is not signed here yet`}
          rule="A version is loaded only with a valid signature of this workspace."
          because="It came with a valid signature of a key that you trust, but the signing key of this workspace was not there at the import."
          nextStep="Unlock the secret store, or make a new signing key. Then sign the version once."
          action={<Button onClick={onSign}>Sign with a reason</Button>}
        />
      )}
      {signature.state === 'missing' && version.origin === 'import' && (
        <Refusal
          title="This version came from outside without a signature"
          rule="A version is loaded only when its origin is confirmed."
          because="Nobody signed these files, so the app cannot tell who made them."
          nextStep="Find out where the files came from. Then accept the version, or retire it."
          action={<Button onClick={onAccept}>Accept with a reason</Button>}
        />
      )}
      {signature.state === 'missing' && version.origin !== 'import' && (
        <Refusal
          title={`${version.name} is not signed yet`}
          rule="A version is loaded only with a valid signature."
          because="It was made before signatures existed, or the secret store was locked when its run ended."
          nextStep="If you made it here, sign it once."
          action={<Button onClick={onSign}>Sign with a reason</Button>}
        />
      )}
      {!version.can_serve && version.serve_reasons.length > 0 && (
        <Notice
          tone={version.traffic_percent > 0 ? 'warn' : 'info'}
          title={
            version.held
              ? `${version.name} is held back, so it answers no real user`
              : version.traffic_percent > 0
                ? 'It takes traffic, but it may not answer real users any more'
                : 'It cannot answer real users yet'
          }
          {...(version.held
            ? { action: <Button onClick={onLetAnswer}>Let it answer again</Button> }
            : canAsk
              ? { action: <Button onClick={onRelease}>Look at the evidence and decide</Button> }
              : {})}
        >
          <ul>
            {version.serve_reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
          {version.serve_next_step}
        </Notice>
      )}
      {version.traffic_percent > 0 && version.audience_reasons.length > 0 && (
        <Notice tone="warn" title="Not everybody who can ask it may see what it learned from">
          <ul>
            {version.audience_reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
          It stays in service until a person decides. {version.audience_next_step}
        </Notice>
      )}
    </>
  );
}

function MadeOf({ version }: { version: VersionDetail }) {
  const settings = Object.entries(version.settings);
  return (
    <Card title="What it is made of">
      <KeyValueList
        items={[
          {
            label: 'Base model',
            value: (
              <>
                {version.base.name}, revision <Digest value={version.base.revision} />, licence:{' '}
                {version.base.licence}
              </>
            ),
          },
          { label: 'Method', value: methodWords(version.method) },
          {
            label: 'Datasets',
            value:
              version.datasets.length === 0
                ? 'The import does not say what it was trained on.'
                : version.datasets.map((it, index) => (
                    <Fragment key={it.dataset_version_id}>
                      {index > 0 && '; '}
                      {it.name ? (
                        <Link to={`/datasets/versions/${it.dataset_version_id}`}>{it.name}</Link>
                      ) : (
                        `${it.dataset_version_id} (not found any more)`
                      )}
                    </Fragment>
                  )),
          },
          {
            label: 'Teachers',
            value: version.teachers.map((it) => it.name).join('; ') || 'None',
          },
          { label: 'Owner', value: version.owner_name },
          { label: 'Origin', value: originWords(version.origin) },
          ...(version.note ? [{ label: 'Note', value: version.note }] : []),
          ...(version.parent_version_id
            ? [
                {
                  label: 'Made from',
                  value: (
                    <Link to={`/registry/versions/${version.parent_version_id}`}>
                      {version.origin === 'build'
                        ? 'The version before the build'
                        : 'An earlier version'}
                    </Link>
                  ),
                },
              ]
            : []),
          {
            label: 'Weights loaded as',
            value: version.precision?.replace(/^(\d+)bit$/, '$1-bit') ?? 'Not recorded',
          },
          { label: 'Trained', value: formatDateTime(version.trained_at) },
          { label: 'Registered', value: formatDateTime(version.registered_at) },
        ]}
      />
      {settings.length > 0 && (
        <details>
          <summary>Settings of the {version.origin === 'build' ? 'build' : 'run'}</summary>
          <KeyValueList
            items={settings.map(([label, value]) => ({
              label: label.replaceAll('_', ' '),
              value: value === null ? 'Not set' : String(value),
            }))}
          />
        </details>
      )}
    </Card>
  );
}

function Release({ version, onEnd }: { version: VersionDetail; onEnd: () => void }) {
  const [newest, ...earlier] = version.decisions;
  return (
    <Card
      title="Release"
      actions={newest?.is_valid && <Button onClick={onEnd}>End the release</Button>}
    >
      {newest ? (
        <>
          <DecisionFacts decision={newest} />
          <p>
            <Link to={`/registry/gates/${newest.gate_id}`}>What was seen at this decision</Link>
          </p>
        </>
      ) : (
        <p>Nobody has decided about this version yet.</p>
      )}
      {earlier.length > 0 && (
        <details>
          <summary>Earlier decisions</summary>
          {earlier.map((decision) => (
            <DecisionFacts key={decision.id} decision={decision} />
          ))}
        </details>
      )}
    </Card>
  );
}

const scoreColumns: ReadonlyArray<Column<Score>> = [
  {
    id: 'against',
    header: 'Compared with',
    cell: (row) => againstWords(row.against),
    minWidth: 14,
  },
  { id: 'slice', header: 'Part of the test set', cell: (row) => row.slice_name ?? 'All cases' },
  { id: 'value', header: 'Score with its interval', cell: scoreWords, minWidth: 14 },
  { id: 'cases', header: 'Cases', cell: (row) => formatNumber(row.cases), align: 'end' },
  { id: 'measured', header: 'Measured', cell: (row) => formatDateTime(row.measured_at) },
];

function Scores({ scores }: { scores: readonly Score[] }) {
  return (
    <DataTable
      label="Scores"
      layout="fit"
      columns={scoreColumns}
      rows={scores}
      rowId={(row) => `${row.evaluation_id} ${row.against} ${row.slice_name ?? ''}`}
      whenEmpty={
        <EmptyState title="Not tested yet">
          Scores appear here when an evaluation of this version ends.
        </EmptyState>
      }
    />
  );
}

const SIGNED_BY = {
  this_workspace: 'Signed by this workspace',
  trusted_key: 'Signed in another workspace, with a key that you confirmed',
  not_signed_by_you: 'Not signed by you. It was accepted with a reason',
} as const;

const fileColumns: ReadonlyArray<Column<VersionDetail['files'][number]>> = [
  { id: 'name', header: 'File', cell: (row) => row.name, minWidth: 16, grow: 2 },
  { id: 'size', header: 'Size', cell: (row) => formatBytes(Number(row.size_bytes)), align: 'end' },
  { id: 'digest', header: 'SHA-256', cell: (row) => <Digest value={row.digest} /> },
];

function Files({ version }: { version: VersionDetail }) {
  const { signature } = version;
  return (
    <Card title="Files and signature">
      <KeyValueList
        items={[
          {
            label: 'Signature',
            value: signature.signed_by ? SIGNED_BY[signature.signed_by] : 'No valid signature',
          },
          ...(signature.fingerprint
            ? [{ label: 'Key', value: <code>{signature.fingerprint}</code> }]
            : []),
          ...(signature.signed_at
            ? [{ label: 'Signed', value: formatDateTime(signature.signed_at) }]
            : []),
          ...(signature.reason ? [{ label: 'Reason', value: signature.reason }] : []),
        ]}
      />
      <DataTable
        label="Files"
        layout="fit"
        columns={fileColumns}
        rows={version.files}
        rowId={(row) => row.name}
      />
    </Card>
  );
}

function History({ version }: { version: VersionDetail }) {
  return (
    <Card title="History">
      <ol>
        <li>{formatDateTime(version.registered_at)}: registered as a candidate.</li>
        {version.history.map((change) => (
          <li key={`${change.at} ${change.after} ${change.traffic_after}`}>
            {formatDateTime(change.at)}: {statusWords(change.before)}
            {change.after !== change.before && ` to ${statusWords(change.after)}`}
            {change.traffic_before !== change.traffic_after &&
              `, traffic from ${change.traffic_before}% to ${change.traffic_after}%`}
            , by {change.actor_name}. Reason: {change.reason}
          </li>
        ))}
      </ol>
    </Card>
  );
}

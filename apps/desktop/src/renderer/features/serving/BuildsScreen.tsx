/** Smaller builds of a version: what each needs, how fast it is, and its own tests (SRV-8). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  CheckboxField,
  DataTable,
  Dialog,
  ErrorState,
  formatMemory,
  formatNumber,
  Load,
  Notice,
  PageHeader,
  type Problem,
  StatusLabel,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { JobLink } from '../../app/JobTray';
import type { VersionBuilds, VersionForm } from './words';

const LOOK_MS = { making: 2000, quiet: 30_000 };

export function BuildsScreen({ params }: ScreenProps) {
  const versionId = params['versionId'] ?? '';
  const [chosen, setChosen] = useState<VersionForm | null>(null);
  const found = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/serving/versions/{version_id}/builds', {
          params: { path: { version_id: versionId } },
          signal,
        }),
      ),
    [versionId],
  );
  const { reload } = found;
  const making = found.status === 'ready' ? found.data.forms.filter((it) => it.job_id).length : 0;
  useEffect(() => {
    const timer = setInterval(reload, making ? LOOK_MS.making : LOOK_MS.quiet);
    return () => clearInterval(timer);
  }, [making, reload]);

  const before = useRef(0);
  useEffect(() => {
    if (making < before.current) announce('A build is not being made any more.');
    before.current = making;
  }, [making]);

  const data = found.status === 'ready' ? found.data : null;
  return (
    <div className="nx-stack">
      <PageHeader
        title={data ? `Smaller builds of ${data.name}` : 'Smaller builds'}
        trail={
          data && <Link to={`/serving/live/${data.line_id}`}>Live version: {data.line_name}</Link>
        }
      >
        Weights with fewer bits need less memory and are often faster, but some answers can be
        worse. So each build is a version of its own. It serves only after it has passed its own
        tests and was released.
      </PageHeader>
      <Load state={found} loadingLabel="Loading the builds">
        {(builds) => (
          <>
            <Forms builds={builds} onMake={setChosen} />
            {chosen && (
              <Make
                builds={builds}
                form={chosen}
                onClose={() => setChosen(null)}
                onStarted={reload}
              />
            )}
          </>
        )}
      </Load>
    </div>
  );
}

const nameOf = (form: VersionForm) => `${form.bits} bits, ${form.method}`;

function Forms({ builds, onMake }: { builds: VersionBuilds; onMake: (it: VersionForm) => void }) {
  const made = builds.forms.filter((it) => it.version_id && !it.is_original);
  const compare = new URLSearchParams({ project: builds.project_id, view: 'compare' });
  if (made[0]?.version_id) compare.set('build', made[0].version_id);
  return (
    <>
      {builds.is_damaged && (
        <Notice tone="bad" title={`The files of ${builds.name} are damaged or were deleted.`}>
          Nobody can make a build from them. Restore them from a backup, or choose another version.
        </Notice>
      )}
      <Card
        title={`Forms of ${builds.name}`}
        actions={
          made.length > 0 && (
            <Link to={`/projects/lines/${builds.line_id}?${compare}`}>
              Compare score, memory and speed
            </Link>
          )
        }
      >
        <DataTable
          label={`Forms of ${builds.name}`}
          layout="fit"
          rows={builds.forms}
          rowId={(it) => `${it.server} ${it.bits}`}
          columns={[
            { id: 'form', header: 'Weights', cell: nameOf },
            {
              id: 'version',
              header: 'Version',
              cell: (it) =>
                it.version_id ? (
                  <Link to={`/registry/versions/${it.version_id}`}>{it.name}</Link>
                ) : (
                  'Not made'
                ),
            },
            { id: 'state', header: 'State', cell: (it) => <State form={it} builds={builds} /> },
            {
              id: 'memory',
              header: 'Memory',
              cell: (it) => `about ${formatMemory(it.memory_bytes)}`,
            },
            {
              id: 'speed',
              header: 'Speed',
              cell: (it) =>
                it.speed
                  ? `${formatNumber(it.speed.tokens_per_second, { maximumFractionDigits: 1 })} tokens per second on ${it.speed.device}`
                  : 'Not measured',
              grow: 2,
            },
            {
              id: 'make',
              header: 'Build',
              cell: (it) =>
                !it.version_id &&
                !it.job_id && (
                  <Button
                    aria-label={`Make a build with ${nameOf(it)}`}
                    blockedReason={
                      builds.is_damaged
                        ? 'Its files are not complete.'
                        : it.blocked_reason
                          ? `${it.blocked_reason} ${it.next_step ?? ''}`.trim()
                          : null
                    }
                    onClick={() => onMake(it)}
                  >
                    Make
                  </Button>
                ),
            },
          ]}
        />
      </Card>
    </>
  );
}

function State({ form, builds }: { form: VersionForm; builds: VersionBuilds }) {
  if (form.job_id) {
    return (
      <>
        <StatusLabel tone="info">Being made</StatusLabel>{' '}
        <JobLink id={form.job_id}>Look at the work</JobLink>
      </>
    );
  }
  if (!form.version_id) return null;
  const released = form.is_released ? (
    <StatusLabel tone="good">Released</StatusLabel>
  ) : (
    <StatusLabel tone="quiet">Not released</StatusLabel>
  );
  if (!form.is_original) return released;
  return (
    <>
      {released}{' '}
      {builds.was_loaded ? 'The original' : 'The original. Its first start will choose this form.'}
    </>
  );
}

interface MakeProps {
  builds: VersionBuilds;
  form: VersionForm;
  onClose: () => void;
  onStarted: () => void;
}

function Make({ builds, form, onClose, onStarted }: MakeProps) {
  const [withTests, setWithTests] = useState(builds.has_tests);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);

  async function start() {
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.POST('/api/v1/serving/versions/{version_id}/builds', {
          params: { path: { version_id: builds.version_id } },
          body: { server: form.server, bits: form.bits, with_tests: withTests },
        }),
      );
      announce(`The build with ${form.bits} bits is being made.`);
      onStarted();
      onClose();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      title={`Make ${builds.name} with ${form.bits} bits?`}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" busy={busy} onClick={start}>
            Make the build
          </Button>
        </>
      }
    >
      <div className="nx-stack">
        <p>
          The app makes the smaller files, loads them once and measures the speed. For that it needs
          about {formatMemory(form.memory_bytes)} of free memory, and a large model takes some
          minutes. {builds.name} stays as it is. When something goes wrong, there is no new version.
        </p>
        {builds.has_tests ? (
          <CheckboxField
            label={`Repeat the tests of ${builds.name} with it`}
            hint="They take as long as before. If there are blind cases, this uses them once more."
            checked={withTests}
            onChange={setWithTests}
          />
        ) : (
          <Notice tone="info" title={`${builds.name} has no finished test.`}>
            So this build gets none by itself. Test both, and then compare them.
          </Notice>
        )}
        {problem && <ErrorState problem={problem} compact />}
      </div>
    </Dialog>
  );
}

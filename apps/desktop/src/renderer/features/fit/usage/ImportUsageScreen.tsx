/** Import token use: choose a file, say what its columns mean, look at the result, import. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  ErrorState,
  FileDrop,
  formatBytes,
  LoadingState,
  Notice,
  PageHeader,
  type Problem,
  Progress,
  toProblem,
} from '@nexgile/ui';
import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../../app/engine';
import type { ScreenProps } from '../../../app/feature';
import { linkTo, NoProject } from '../project';
import { CheckFile } from './CheckFile';
import { ENDINGS, openFile, systemChooser } from './openFile';
import { ReportView } from './ReportView';
import { type UsageFile, type UsageImport, whole } from './text';

type Step =
  | { at: 'choose' }
  | { at: 'opening' }
  | { at: 'check'; file: UsageFile }
  | { at: 'import'; id: string };

export function ImportUsageScreen(props: ScreenProps) {
  const { projectId } = props;
  const back = linkTo(props, '/fit/usage');
  const [step, setStep] = useState<Step>({ at: 'choose' });
  const [problem, setProblem] = useState<Problem | null>(null);
  const choose = systemChooser();

  async function open(chosen: () => Promise<UsageFile | null>) {
    setProblem(null);
    setStep({ at: 'opening' });
    try {
      const file = await chosen();
      setStep(file ? { at: 'check', file } : { at: 'choose' });
    } catch (error) {
      setProblem(toProblem(error));
      setStep({ at: 'choose' });
    }
  }

  function startAgain() {
    if (step.at === 'check') {
      // The engine forgets the file by itself too, so a failure here changes nothing.
      void engine.DELETE('/api/v1/fit/usage/files/{file_id}', {
        params: { path: { file_id: step.file.id } },
      });
    }
    setStep({ at: 'choose' });
  }

  return (
    <div className="nx-stack">
      <PageHeader title="Import token use" trail={<Link to={back}>Token use</Link>}>
        A file that says how many tokens your AI tasks used, and what they cost.
      </PageHeader>
      {!projectId ? (
        <NoProject what="Token use" />
      ) : step.at === 'check' ? (
        <CheckFile
          file={step.file}
          projectId={projectId}
          onStarted={(id) => setStep({ at: 'import', id })}
          onBack={startAgain}
        />
      ) : step.at === 'import' ? (
        <Importing id={step.id} back={back} onAgain={() => setStep({ at: 'choose' })} />
      ) : step.at === 'opening' ? (
        <LoadingState label="Looking at the file" />
      ) : (
        <div className="nx-stack">
          <FileDrop
            label="A CSV or JSONL file with token use"
            accept={ENDINGS}
            multiple={false}
            onFiles={([file]) => {
              if (file) void open(() => openFile(file));
            }}
            {...(choose ? { onChoose: () => void open(choose) } : {})}
          >
            <span className="nx-hint">
              One line for each request, or for each day and task. The first line of a CSV file
              names the columns. The file can have any size.
            </span>
          </FileDrop>
          {problem && <ErrorState problem={problem} compact />}
          <p className="nx-hint">
            Useful columns are the date, the task, the model, the input tokens, the output tokens
            and the spend. You say in the next step which column is which. Prompts and answers in
            the file are never read into the app.
          </p>
        </div>
      )}
    </div>
  );
}

const LOOK_EVERY_MS = 700;

function Importing(props: { id: string; back: string; onAgain: () => void }) {
  const { id } = props;
  const navigate = useNavigate();
  const [found, setFound] = useState<UsageImport | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [stopping, setStopping] = useState(false);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const stop = new AbortController();
    async function look() {
      try {
        const now = await unwrap(
          engine.GET('/api/v1/fit/usage/imports/{import_id}', {
            params: { path: { import_id: id } },
            signal: stop.signal,
          }),
        );
        setFound(now);
        setProblem(null);
        if (now.state === 'running') timer = setTimeout(look, LOOK_EVERY_MS);
      } catch (error) {
        if (stop.signal.aborted) return;
        setProblem(toProblem(error));
        timer = setTimeout(look, 5 * LOOK_EVERY_MS);
      }
    }
    void look();
    return () => {
      stop.abort();
      clearTimeout(timer);
    };
  }, [id]);

  if (!found) {
    return problem ? <ErrorState problem={problem} /> : <LoadingState label="Starting" />;
  }
  if (found.state === 'running') {
    return (
      <div className="nx-stack">
        <Progress
          label={`Reading “${found.file_name}”`}
          value={found.percent / 100}
          detail={`${whole(found.lines_read)} lines so far, ${formatBytes(Number(found.size))} in all`}
        />
        <p>You can leave this screen. The import goes on, and “Files” shows when it is ready.</p>
        <div className="nx-row">
          <Button
            blockedReason={stopping ? 'The import is being stopped.' : null}
            onClick={() => {
              setStopping(true);
              void engine.POST('/api/v1/fit/usage/imports/{import_id}/cancel', {
                params: { path: { import_id: id } },
              });
            }}
          >
            Stop the import
          </Button>
        </div>
      </div>
    );
  }
  return (
    <div className="nx-stack">
      <div role="status">
        <Result found={found} />
      </div>
      <div className="nx-row">
        <Button variant="primary" onClick={() => void navigate(props.back)}>
          Show the ranking
        </Button>
        <Button onClick={props.onAgain}>Import another file</Button>
      </div>
      {found.state === 'done' && found.report && <ReportView report={found.report} />}
    </div>
  );
}

function Result({ found }: { found: UsageImport }) {
  if (found.state === 'done') {
    return <Notice tone="good" title={`“${found.file_name}” is imported.`} />;
  }
  if (found.state === 'already_imported') {
    return (
      <Notice tone="info" title={`“${found.file_name}” was already imported.`}>
        Its content is the same as that of an earlier file, so nothing was added.
      </Notice>
    );
  }
  if (found.state === 'cancelled') {
    return <Notice tone="info" title="The import was stopped. Nothing was added." />;
  }
  return (
    <Notice tone="bad" title={found.problem ?? 'This import does not count.'}>
      {found.next_step}
    </Notice>
  );
}

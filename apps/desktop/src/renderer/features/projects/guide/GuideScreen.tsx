/** All steps of one model line: how far each is, what the app does there, and what the user decides. */
import { Button, Card, Load, Notice, PageHeader, RadioField } from '@nexgile/ui';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import type { ScreenProps } from '../../../app/feature';
import { useRights } from '../../../app/rights';
import { linePath } from '../words';
import '../projects.css';
import { Stop } from './GuideBar';
import { StepActions, StepNow, StepState, StepText } from './StepText';
import { changeGuide, useAction, useGuide, useStepPath } from './use-guide';
import { type Guide, STARTS, type Start, STEP_WORDS, type Step } from './words';

export function GuideScreen({ params }: ScreenProps) {
  const lineId = params.id ?? '';
  const guide = useGuide(lineId);
  const line = guide.status === 'ready' ? guide.data : null;
  return (
    <div className="nx-stack">
      <PageHeader
        title={line ? `Guide: ${line.line_name}` : 'Guide'}
        trail={
          line ? (
            <Link to={linePath({ id: line.line_id, project_id: line.project_id })}>
              {line.line_name}
            </Link>
          ) : (
            <Link to="/projects">Model lines</Link>
          )
        }
      >
        From a task to a model that is checked while it works. You can stop after every step. What
        you have done stays, and the guide goes on from there.
      </PageHeader>
      <Load state={guide} loadingLabel="Asking each part how far it is">
        {(found) => <Steps guide={found} onChanged={guide.reload} />}
      </Load>
    </div>
  );
}

function Steps({ guide, onChanged }: { guide: Guide; onChanged: () => void }) {
  const current = guide.steps.find((one) => one.id === guide.current);
  return (
    <>
      <Begin guide={guide} onChanged={onChanged} />
      {current && guide.stop && <Stop guide={guide} step={current} />}
      {!current &&
        (guide.is_sample ? (
          <Notice tone="good" title="You have seen the whole way">
            This was practice. For your own work, create a project with a model line, and start the
            guide there.
          </Notice>
        ) : (
          <Notice tone="good" title="Every step is done">
            The live checks go on. Come back here when something has to be done again.
          </Notice>
        ))}
      <ol className="projects-guide-steps" aria-label="Steps of the guide">
        {guide.steps.map((step) => (
          <li key={step.id} aria-current={step.id === guide.current ? 'step' : undefined}>
            <OneStep guide={guide} step={step} onChanged={onChanged} />
          </li>
        ))}
      </ol>
    </>
  );
}

/** Start, go on, or leave. It also asks what the user has, because that decides the first step. */
function Begin({ guide, onChanged }: { guide: Guide; onChanged: () => void }) {
  const navigate = useNavigate();
  const pathOf = useStepPath();
  const [start, setStart] = useState<Start>(guide.starts_from);
  const { busy, problem, run } = useAction();
  const mayBuild = useRights()('build', guide.project_id);
  const change = (isOpen: boolean) =>
    run(isOpen ? 'open' : 'leave', async () => {
      const now = await changeGuide(guide.line_id, isOpen, start);
      const step = now.steps.find((one) => one.id === now.current);
      const path = isOpen && !now.stop && step ? pathOf(now, step) : null;
      if (path) void navigate(path);
      else onChanged();
    });
  if (!mayBuild) return null;
  return (
    <Card title={guide.started_at ? 'Go on with the guide' : 'Start with the guide'}>
      <div className="nx-stack">
        {!guide.is_sample && (
          <RadioField<Start>
            label="What do you have?"
            value={start}
            options={STARTS}
            onChange={setStart}
          />
        )}
        <p>While the guide is open, it stands above the screens and says what comes next.</p>
        {problem && <Notice tone="bad">{problem}</Notice>}
        <div className="projects-guide-actions">
          <Button variant="primary" busy={busy === 'open'} onClick={() => change(true)}>
            {guide.started_at ? 'Go on' : 'Start the guide'}
          </Button>
          {guide.is_open && (
            <Button busy={busy === 'leave'} onClick={() => change(false)}>
              Leave the guide
            </Button>
          )}
        </div>
      </div>
    </Card>
  );
}

function OneStep(props: { guide: Guide; step: Step; onChanged: () => void }) {
  const { guide, step, onChanged } = props;
  const pathOf = useStepPath();
  const path = pathOf(guide, step);
  return (
    <Card title={`${step.number}. ${step.title}`} actions={<StepState step={step} />}>
      <StepNow step={step} />
      <StepText guide={guide} step={step} />
      <div className="projects-guide-actions">
        {path && <Link to={path}>{STEP_WORDS[step.id].open}</Link>}
        <StepActions guide={guide} step={step} onChanged={onChanged} />
      </div>
    </Card>
  );
}

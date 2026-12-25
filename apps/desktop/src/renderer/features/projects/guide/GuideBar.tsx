/** The guide above the real screens (WS-6). It says what to do now, and wraps the screens as they are. */
import { announce, Button, cx, Notice, SampleDataNotice } from '@nexgile/ui';
import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router';
import { useOpenProject } from '../../../app/projects';
import { useRights } from '../../../app/rights';
import { StepActions, StepNow, StepState, StepText } from './StepText';
import { changeGuide, useAction, useOpenGuide, useStepPath } from './use-guide';
import { type Guide, guidePath, STEP_WORDS, type Step } from './words';

const KEY = 'nx.guide.short';

/** Above every screen: the mark of the practice project, and the guide when it is open. */
export function AboveScreens() {
  const { projectId, projects } = useOpenProject();
  const project =
    projects?.status === 'ready' ? projects.data.find((one) => one.id === projectId) : undefined;
  const { guide, reload } = useOpenGuide(projectId);
  const { pathname } = useLocation();
  // The guide belongs to the line and not to a person. Who only looks could not close it.
  const mayBuild = useRights()('build', projectId);
  const isShown = mayBuild && guide !== null && pathname !== guidePath(guide).split('?')[0];
  return (
    <>
      {project?.sample && (
        <SampleDataNotice>
          This is the practice project. Everything in it is made up, and it counts in no report on
          your work. Please put no real data into it.
        </SampleDataNotice>
      )}
      {isShown && <Bar key={guide.line_id} guide={guide} onChanged={reload} />}
    </>
  );
}

function Bar({ guide, onChanged }: { guide: Guide; onChanged: () => void }) {
  const [isShort, setShort] = useState(() => localStorage.getItem(KEY) === '1');
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const pathOf = useStepPath();
  const { busy, problem, run } = useAction();
  const step = guide.steps.find((one) => one.id === guide.current) ?? null;
  useSpokenStep(step);

  const path = step && pathOf(guide, step);
  // "/datasets/versions/1" belongs to "/datasets". Then the user is there already.
  const isThere = path !== null && pathname.split('/')[1] === path.split(/[/?]/)[1];
  const leave = () =>
    run('leave', async () => {
      await changeGuide(guide.line_id, false);
      onChanged();
      announce('The guide is closed. The page of the model line opens it again.');
    });
  const shorten = () => {
    localStorage.setItem(KEY, isShort ? '0' : '1');
    setShort(!isShort);
  };
  return (
    <section
      className={cx('projects-guide', guide.stop && 'projects-guide-stopped')}
      aria-label="Guide"
    >
      <div className="projects-guide-head">
        <p>
          <strong>
            {step ? (
              <>
                Step {step.number} of {guide.steps.length}: {step.title}
              </>
            ) : (
              'Every step of the guide is done'
            )}
          </strong>{' '}
          {step && <StepState step={step} />}
          <br />
          <span className="nx-hint">
            Guide for <bdi>{guide.line_name}</bdi>
          </span>
        </p>
        <div className="projects-guide-actions">
          {step && path && !isThere && (
            <Button size="small" variant="primary" onClick={() => void navigate(path)}>
              {STEP_WORDS[step.id].open}
            </Button>
          )}
          {step && <StepActions key={step.id} guide={guide} step={step} onChanged={onChanged} />}
          <Link to={guidePath(guide)}>All steps</Link>
          {step && !guide.stop && (
            <Button size="small" variant="quiet" aria-expanded={!isShort} onClick={shorten}>
              {isShort ? 'Say more' : 'Say less'}
            </Button>
          )}
          <Button size="small" variant="quiet" busy={busy === 'leave'} onClick={leave}>
            Leave the guide
          </Button>
        </div>
      </div>
      {problem && <Notice tone="bad">{problem}</Notice>}
      {step && guide.stop && <Stop guide={guide} step={step} />}
      {step && !guide.stop && !isShort && (
        <>
          <StepNow step={step} />
          <StepText guide={guide} step={step} />
          <CannotTrain guide={guide} step={step} />
        </>
      )}
    </section>
  );
}

/** Says early what will stop the training, while the data can still be prepared. */
function CannotTrain({ guide, step }: { guide: Guide; step: Step }) {
  const train = guide.steps.find((one) => one.id === 'train');
  if (!guide.cannot_train_because || !train || step.number >= train.number) return null;
  return (
    <p className="nx-hint">
      Good to know now: {guide.cannot_train_because} You can prepare everything else here, and add a
      GPU server before step {train.number}.
    </p>
  );
}

export function Stop({ guide, step }: { guide: Guide; step: Step }) {
  const navigate = useNavigate();
  if (guide.stop === 'do_not_fine_tune') {
    return (
      <Notice tone="warn" title="Do not fine-tune this task">
        <p dir="auto">
          {step.reason} {step.next_step}
        </p>
        <p>
          The guide stops here, and that is a good result: nothing was spent. If there is a reason
          to train in spite of it, a named person can overrule the answer on the page “Fit check”.
        </p>
      </Notice>
    );
  }
  return (
    <Notice
      tone="warn"
      title="Nothing here can train a model"
      action={
        <Button size="small" onClick={() => void navigate('/compute')}>
          Add a GPU server
        </Button>
      }
    >
      <p dir="auto">
        {step.reason} {step.next_step}
      </p>
    </Notice>
  );
}

/** For people who do not see the bar change while they work on the screen below it. */
function useSpokenStep(step: Step | null): void {
  const before = useRef(step?.id);
  useEffect(() => {
    if (before.current === step?.id) return;
    before.current = step?.id;
    announce(
      step
        ? `The guide goes on with step ${step.number}: ${step.title}.`
        : 'Every step of the guide is done.',
    );
  }, [step]);
}

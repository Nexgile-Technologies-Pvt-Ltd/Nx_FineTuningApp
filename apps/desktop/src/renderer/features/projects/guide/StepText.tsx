/** What the app does and what the user decides, the same in the bar and on the page of the guide. */
import { Button, Notice, StatusLabel } from '@nexgile/ui';
import { useRights } from '../../../app/rights';
import { savePracticeFile, sayStep, useAction } from './use-guide';
import { type Guide, STEP_STATES, STEP_WORDS, type Step } from './words';

export function StepState({ step }: { step: Step }) {
  const look = STEP_STATES[step.state];
  return (
    <StatusLabel tone={look.tone} icon={look.icon}>
      {look.words}
    </StatusLabel>
  );
}

export function StepText({ guide, step }: { guide: Guide; step: Step }) {
  const words = STEP_WORDS[step.id];
  const id = `guide-${step.id}`;
  return (
    <div className="projects-guide-texts">
      <div>
        <p id={`${id}-app`}>
          <strong>The app will</strong>
        </p>
        <ul aria-labelledby={`${id}-app`}>
          {words.app.map((one) => (
            <li key={one}>{one}</li>
          ))}
        </ul>
      </div>
      <div>
        <p id={`${id}-you`}>
          <strong>You decide</strong>
        </p>
        <ul aria-labelledby={`${id}-you`}>
          {words.you.map((one) => (
            <li key={one}>{one}</li>
          ))}
        </ul>
      </div>
      {guide.is_sample && words.practice && (
        <div>
          <p>
            <strong>For practice</strong>
          </p>
          <p>{words.practice}</p>
        </div>
      )}
    </div>
  );
}

/** How the step stands, in the words of the module behind it. */
export function StepNow({ step }: { step: Step }) {
  return (
    <div className="projects-guide-now">
      <p dir="auto">
        {step.reason} {step.next_step}
      </p>
      {step.missing.length > 0 && (
        <ul aria-label="What is missing for an answer">
          {step.missing.map((one) => (
            <li key={one}>{one}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The practice file, "I have done this" where the app cannot see it, and "Skip this step". */
export function StepActions(props: { guide: Guide; step: Step; onChanged: () => void }) {
  const { guide, step, onChanged } = props;
  const { busy, problem, run } = useAction();
  const asks = useRights()('build', guide.project_id) && step.asks_user;
  const file = guide.is_sample ? STEP_WORDS[step.id].file : undefined;
  const isSaid = step.said_at !== null;
  const say = (done: boolean) =>
    run('say', async () => {
      await sayStep(guide.line_id, step.id, done);
      onChanged();
    });
  return (
    <>
      {file && (
        <Button
          size="small"
          icon="download"
          busy={busy === 'file'}
          onClick={() => run('file', () => savePracticeFile(guide.line_id, step.id))}
        >
          {file.label}
        </Button>
      )}
      {asks && !isSaid && (
        <Button size="small" busy={busy === 'say'} onClick={() => say(true)}>
          {step.can_skip ? 'Skip this step' : 'This step is done'}
        </Button>
      )}
      {asks && isSaid && (
        <Button size="small" busy={busy === 'say'} onClick={() => say(false)}>
          {step.state === 'not_needed' ? 'Do not skip it' : 'It is not done yet'}
        </Button>
      )}
      {problem && <Notice tone="bad">{problem}</Notice>}
    </>
  );
}

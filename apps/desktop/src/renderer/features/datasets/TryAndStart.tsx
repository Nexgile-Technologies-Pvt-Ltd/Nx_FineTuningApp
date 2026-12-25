/** The two steps to a run that costs money: try a few, see the cost, and only then start it all. */
import { announce, Button } from '@nexgile/ui';
import { useAction } from './api';
import { RunProblem } from './RunProblem';

export function TryAndStart<Preview>(props: {
  /** Why it cannot go on with these settings, for example “Choose a teacher first.” */
  wrong: string | null;
  tryLabel: string;
  tryIt: () => Promise<Preview>;
  startLabel: string;
  start: () => Promise<void>;
  /** The settings were tried, and not changed since. */
  tried: boolean;
  onTried: (preview: Preview | null) => void;
}) {
  const { wrong } = props;
  const action = useAction();
  return (
    <>
      {action.problem && <RunProblem problem={action.problem} />}
      <div className="nx-row">
        <Button
          busy={action.busy}
          blockedReason={wrong}
          onClick={() =>
            void action.run(async () => {
              props.onTried(await props.tryIt());
              announce('The preview is ready.');
            })
          }
        >
          {props.tryLabel}
        </Button>
        <Button
          variant="primary"
          busy={action.busy}
          blockedReason={
            wrong ?? (props.tried ? null : `${props.tryLabel} first, to see the cost.`)
          }
          onClick={() =>
            void action.run(async () => {
              await props.start();
              props.onTried(null);
            })
          }
        >
          {props.startLabel}
        </Button>
      </div>
    </>
  );
}

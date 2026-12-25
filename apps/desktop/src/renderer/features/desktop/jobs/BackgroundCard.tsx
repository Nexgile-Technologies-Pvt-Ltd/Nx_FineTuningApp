/** Settings for work without a window. Shown on the settings screen, in the app only. */
import {
  Card,
  CheckboxField,
  ErrorState,
  Load,
  RadioField,
  toProblem,
  type Problem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import type { BackgroundSettings, KeepAwake } from '../../../../preload/contract';
import { background } from './background';

export function BackgroundCard() {
  const bridge = background();
  const loaded = useRequest(async () => bridge && (await bridge.settings()), []);
  const [changed, setChanged] = useState<BackgroundSettings | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  if (!bridge) return null;

  const change = async (part: Partial<BackgroundSettings>) => {
    setProblem(null);
    try {
      setChanged(await bridge.change(part));
    } catch (error) {
      setProblem(toProblem(error));
    }
  };
  return (
    <Card title="Work in the background">
      <p>
        When you close the window while a job works, the app stays open without it, and an icon
        shows the progress. When you quit, the app asks first.
      </p>
      <Load state={loaded} loadingLabel="Loading the settings">
        {(first) => {
          const settings = changed ?? first;
          if (!settings) return null;
          return (
            <div className="nx-stack">
              <RadioField<KeepAwake>
                label="Keep the computer awake while a job works"
                value={settings.keepAwake}
                onChange={(keepAwake) => void change({ keepAwake })}
                options={[
                  {
                    value: 'plugged_in',
                    label: 'Only when it is plugged in',
                    hint: 'On battery the computer sleeps as usual, and the job goes on when it wakes up.',
                  },
                  {
                    value: 'always',
                    label: 'Always',
                    hint: 'The battery empties faster, because work with a model needs much power. At 15% the app pauses the jobs until the computer is plugged in.',
                  },
                  {
                    value: 'never',
                    label: 'Never',
                    hint: 'The computer sleeps as usual, also in the middle of a job.',
                  },
                ]}
              />
              {settings.startAtLogin !== null && (
                <CheckboxField
                  label="Go on with jobs after a restart of the computer"
                  hint="The app starts when you log in, without a window, and ends by itself when there is nothing to do. Interrupted jobs go on from their last saved point without a question."
                  checked={settings.startAtLogin}
                  onChange={(startAtLogin) => void change({ startAtLogin })}
                />
              )}
              {problem && <ErrorState problem={problem} compact />}
            </div>
          );
        }}
      </Load>
    </Card>
  );
}

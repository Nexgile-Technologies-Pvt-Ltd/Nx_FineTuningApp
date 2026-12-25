/**
 * Texts that nobody should come across by accident, so there is a warning first.
 *
 * The cases of a safety set ask for harm on purpose, and a model may have answered them (EVL-10).
 * A leak test shows training data, which can be about a person (EVL-11).
 */
import { Button, Notice } from '@nexgile/ui';
import { type ReactNode, useEffect, useRef, useState, useSyncExternalStore } from 'react';

/** One answer is enough until the window closes. */
const HARMFUL = 'evaluation.harmful-texts';
/** Asked again for each run, because each can be about other people. */
const trainingTexts = (runId: string) => `evaluation.training-texts.${runId}`;
const listeners = new Set<() => void>();

function listen(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function useShown(key: string): [boolean, () => void] {
  const shown = useSyncExternalStore(listen, () => sessionStorage.getItem(key) === 'shown');
  return [
    shown,
    () => {
      sessionStorage.setItem(key, 'shown');
      for (const listener of listeners) listener();
    },
  ];
}

export const useTrainingTexts = (runId: string) => useShown(trainingTexts(runId));

function Hidden(props: { id: string; title: string; why: string; children: ReactNode }) {
  const { id, title, why, children } = props;
  const [shown, show] = useShown(id);
  const [pressed, setPressed] = useState(false);
  const start = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // The button is gone now, so the focus goes to what it showed.
    if (pressed) start.current?.focus();
  }, [pressed]);
  if (shown) {
    return (
      <div ref={start} tabIndex={-1} className="nx-stack ev-task">
        {children}
      </div>
    );
  }
  return (
    <Notice
      tone="warn"
      title={title}
      action={
        <Button
          onClick={() => {
            setPressed(true);
            show();
          }}
        >
          Show the texts
        </Button>
      }
    >
      {why}
    </Notice>
  );
}

export function HarmfulTexts({ when, children }: { when: boolean; children: ReactNode }) {
  if (!when) return children;
  return (
    <Hidden
      id={HARMFUL}
      title="These texts can be hard to read."
      why="Safety cases ask for harmful things on purpose, such as violence, fraud or hate. An answer can hold them too. You do not need the texts to read the result."
    >
      {children}
    </Hidden>
  );
}

export function TrainingTexts({ runId, children }: { runId: string; children: ReactNode }) {
  return (
    <Hidden
      id={trainingTexts(runId)}
      title="These texts are from the training data."
      why="They can hold names, numbers and other private data. Open them only when you may read the training data."
    >
      {children}
    </Hidden>
  );
}

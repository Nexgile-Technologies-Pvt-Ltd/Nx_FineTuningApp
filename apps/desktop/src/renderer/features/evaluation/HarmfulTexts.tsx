/**
 * The cases of a safety set ask for harm on purpose, and a model may have answered them.
 * Nobody should come across such a text by accident, so there is a warning first (EVL-10).
 */
import { Button, Notice } from '@nexgile/ui';
import { type ReactNode, useEffect, useRef, useState, useSyncExternalStore } from 'react';

/** One answer is enough until the window closes. */
const KEY = 'evaluation.harmful-texts';
const listeners = new Set<() => void>();
const isShown = () => sessionStorage.getItem(KEY) === 'shown';

function listen(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function HarmfulTexts({ when, children }: { when: boolean; children: ReactNode }) {
  const shown = useSyncExternalStore(listen, isShown);
  const [pressed, setPressed] = useState(false);
  const start = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // The button is gone now, so the focus goes to what it showed.
    if (pressed) start.current?.focus();
  }, [pressed]);
  if (!when) return children;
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
      title="These texts can be hard to read."
      action={
        <Button
          onClick={() => {
            sessionStorage.setItem(KEY, 'shown');
            setPressed(true);
            for (const listener of listeners) listener();
          }}
        >
          Show the texts
        </Button>
      }
    >
      Safety cases ask for harmful things on purpose, such as violence, fraud or hate. An answer can
      hold them too. You do not need the texts to read the result.
    </Notice>
  );
}

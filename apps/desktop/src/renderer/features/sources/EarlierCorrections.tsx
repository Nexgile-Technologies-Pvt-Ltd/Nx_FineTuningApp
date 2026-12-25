import type { Schemas } from '@nexgile/api-client';
import { Button, Card, formatNumber } from '@nexgile/ui';
import { useState } from 'react';

type Earlier = Schemas['EarlierCorrection'];

/** What a person had corrected before the text became another one. Nothing is used by itself. */
export function EarlierCorrections(props: {
  items: readonly Earlier[];
  goTo: (page: number) => void;
  /** Puts one into the correction that is being written. */
  onUse: (item: Earlier) => void;
}) {
  const { items, goTo, onUse } = props;
  const [used, setUsed] = useState<ReadonlySet<number>>(new Set());
  function use(index: number, item: Earlier) {
    onUse(item);
    goTo(item.page);
    setUsed((old) => new Set(old).add(index));
  }
  return (
    <Card title="Corrections of the text before this one">
      <p>
        They are not in the text below. Use those that are still right, then save. If you accept the
        text as it is, they are let go.
      </p>
      <ul className="sources-passages">
        {items.map((item, index) => (
          <li key={index} className="nx-stack sources-change">
            <ChangeWords change={item} />
            <div className="nx-row">
              {item.is_done ? (
                <span>The new text is right here already.</span>
              ) : used.has(index) ? (
                <span>Used in your correction, not saved yet.</span>
              ) : item.fits ? (
                <Button
                  size="small"
                  aria-label={`Use correction ${index + 1} again`}
                  onClick={() => use(index, item)}
                >
                  Use it again
                </Button>
              ) : (
                <span>The new text has other words here. Look at the page.</span>
              )}
              <Button size="small" variant="quiet" onClick={() => goTo(item.page)}>
                {`Show page ${formatNumber(item.page)}`}
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

/** The old and the new words, with words beside them, so that colour is not needed. */
export function ChangeWords({ change }: { change: Schemas['TextChange'] }) {
  return (
    <dl className="sources-before-after">
      <dt>Before</dt>
      <dd dir="auto">{change.before ?? '(not there)'}</dd>
      <dt>After</dt>
      <dd dir="auto">{change.after ?? '(taken out)'}</dd>
    </dl>
  );
}

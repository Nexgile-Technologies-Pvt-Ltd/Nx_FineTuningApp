import { unwrap } from '@nexgile/api-client';
import { CodeView, Load, useRequest } from '@nexgile/ui';
import { useState } from 'react';
import { engine } from '../../app/engine';

/** What the administrator has to set up. The user copies it and passes it on. */
export function Guide({ kind }: { kind: string }) {
  const [open, setOpen] = useState(false);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>The guide for your administrator</summary>
      {open && <Text kind={kind} />}
    </details>
  );
}

function Text({ kind }: { kind: string }) {
  const state = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/sources/kinds/{kind}/guide', { params: { path: { kind } }, signal }),
      ),
    [kind],
  );
  return (
    <Load state={state} loadingLabel="Loading the guide">
      {({ text }) => <CodeView label="Copy it, and send it to your administrator" text={text} />}
    </Load>
  );
}

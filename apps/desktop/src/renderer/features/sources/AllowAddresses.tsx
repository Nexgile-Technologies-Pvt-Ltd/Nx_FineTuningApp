import type { Schemas } from '@nexgile/api-client';
import { Button, ErrorState, Notice, type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';
import { changeSource } from './requests';

type Source = Schemas['SourceInfo'];

/** The addresses that a source needs and that the user has not allowed. */
export const closedAddresses = (source: Source) =>
  source.addresses.filter(({ is_allowed }) => !is_allowed).map(({ name }) => name);

/** Asks for each address that came up later: another region, or the sign-in of a profile. */
export function AllowAddresses(props: { source: Source; onAllowed: () => void }) {
  const { source, onAllowed } = props;
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const closed = closedAddresses(source);
  if (closed.length === 0) return null;

  async function allow() {
    setProblem(null);
    setBusy(true);
    try {
      await changeSource(source.id, { allow_addresses: closed });
      onAllowed();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Notice tone="warn" title="This source needs an address that you have not allowed">
      <div className="nx-stack">
        <p>
          Let the app connect to <strong dir="ltr">{closed.join(', ')}</strong>? The app only reads
          there. You can take this back under Security.
        </p>
        <div>
          <Button variant="primary" busy={busy} onClick={() => void allow()}>
            Allow
          </Button>
        </div>
        {problem && <ErrorState problem={problem} compact />}
      </div>
    </Notice>
  );
}

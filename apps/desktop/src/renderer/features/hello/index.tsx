/** The screen of `hello`, the example module. Copy this folder for your own module. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  EmptyState,
  ErrorState,
  formatDateTime,
  Load,
  PageHeader,
  type Problem,
  TextField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { type FormEvent, useState } from 'react';
import { engine } from '../../app/engine';

export default function HelloScreen() {
  const [name, setName] = useState('');
  const [problem, setProblem] = useState<Problem>();
  const greetings = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/hello/greetings', { signal })),
    [],
  );

  async function greet(event: FormEvent) {
    event.preventDefault();
    setProblem(undefined);
    try {
      await unwrap(engine.POST('/api/v1/hello/greetings', { body: { name } }));
      setName('');
      if (greetings.status !== 'loading') greetings.reload();
    } catch (error) {
      setProblem(toProblem(error));
    }
  }

  return (
    <>
      <PageHeader title="Hello" />
      <form onSubmit={greet}>
        <TextField label="Name" value={name} maxLength={200} onChange={setName} />
        <Button type="submit">Greet</Button>
      </form>
      {problem && <ErrorState problem={problem} compact />}
      <Load
        state={greetings}
        loadingLabel="Loading greetings"
        isEmpty={(page) => page.items.length === 0}
        whenEmpty={
          <EmptyState title="No greetings yet">Type a name to add the first one.</EmptyState>
        }
      >
        {(page) => (
          <ul aria-label="Greetings">
            {page.items.map((greeting) => (
              <li key={greeting.id}>
                {greeting.message}{' '}
                <time dateTime={greeting.created_at}>{formatDateTime(greeting.created_at)}</time>
              </li>
            ))}
          </ul>
        )}
      </Load>
    </>
  );
}

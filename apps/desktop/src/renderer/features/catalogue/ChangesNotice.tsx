/** On the list of models: what waits for a decision, what ends soon, and an old list (CAT-6). */
import { unwrap } from '@nexgile/api-client';
import { Button, Notice, plural, useRequest } from '@nexgile/ui';
import { useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import { useLiveReload } from '../../app/live';
import { formatDay } from './words';

export function ChangesNotice() {
  const navigate = useNavigate();
  const updates = useRequest(
    (signal) => unwrap(engine.GET('/api/v1/catalogue/updates', { signal })),
    [],
  );
  useLiveReload(['catalogue.terms_changed'], () => 'reload' in updates && updates.reload());
  if (updates.status !== 'ready') return null;
  const { open_count: open, soon, is_old: isOld, in_use: list } = updates.data;
  const [next] = soon;
  const look = (
    <Button size="small" onClick={() => navigate('/catalogue/changes')}>
      Show the changes
    </Button>
  );
  if (open > 0) {
    return (
      <Notice
        tone="warn"
        title={`${plural(open, 'decision waits', 'decisions wait')} for you: licences, terms or retirement dates changed.`}
        action={look}
      />
    );
  }
  if (next) {
    return (
      <Notice
        tone="warn"
        title={`${plural(soon.length, 'model is', 'models are')} switched off soon. The first is ${next.model_name}, on ${formatDay(next.retires_on)}.`}
        action={look}
      />
    );
  }
  if (isOld) {
    return (
      <Notice
        tone="warn"
        title={`This list is from ${formatDay(list.released_on)}. Licences and terms may have changed since then.`}
        action={look}
      />
    );
  }
  return null;
}

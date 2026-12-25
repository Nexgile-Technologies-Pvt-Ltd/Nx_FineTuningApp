/** What a repeated check has found and nobody has read yet. It stands above the answer. */
import { unwrap } from '@nexgile/api-client';
import { Button, ErrorState, Notice } from '@nexgile/ui';
import { engine } from '../../../app/engine';
import { useWork } from './useWork';
import type { Alert } from './words';

export function CheckAlert(props: { alert: Alert; onShow: () => void; onSeen: () => void }) {
  const { alert, onShow, onSeen } = props;
  const seen = useWork(async () => {
    await unwrap(
      engine.POST('/api/v1/fit/checks/{check_id}/seen', {
        params: { path: { check_id: alert.check_id } },
        body: { note: '' },
      }),
    );
    onSeen();
  });
  return (
    <Notice
      tone="warn"
      title={alert.headline}
      action={
        <div className="nx-row">
          <Button onClick={onShow}>Show what changed</Button>
          <Button busy={seen.busy} onClick={() => void seen.run()}>
            I have read this
          </Button>
        </div>
      }
    >
      <p>{alert.detail}</p>
      {seen.problem && <ErrorState problem={seen.problem} compact />}
    </Notice>
  );
}

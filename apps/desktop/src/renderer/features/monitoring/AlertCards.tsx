/** Open alerts, and those that were closed (MON-1, MON-2). */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  type Column,
  DataTable,
  Dialog,
  EmptyState,
  Form,
  formatDateTime,
  formatNumber,
  Notice,
  TextAreaField,
  useForm,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link, useLocation } from 'react-router';
import { engine } from '../../app/engine';
import { type Alert, alertKindWords, alertPath } from './words';

interface AlertCardsProps {
  alerts: readonly Alert[];
  onClosed: () => void;
}

/** One notice for each problem. The count says how often it came up. */
export function AlertCards({ alerts, onClosed }: AlertCardsProps) {
  const [closing, setClosing] = useState<Alert>();
  const { pathname } = useLocation();
  return (
    <>
      {alerts.map((alert) => (
        <Notice
          key={alert.id}
          tone="bad"
          title={alert.title}
          action={
            <div className="monitoring-alert-actions">
              {alertPath(alert) !== pathname && <Link to={alertPath(alert)}>Look into it</Link>}
              <Button onClick={() => setClosing(alert)}>Close with a reason</Button>
            </div>
          }
        >
          <p>{alert.detail}</p>
          <p>{alert.next_step}</p>
          <p className="monitoring-quiet">
            {alertKindWords(alert.kind)}. {howOften(alert)}
          </p>
        </Notice>
      ))}
      {closing && (
        <CloseDialog
          alert={closing}
          onClose={() => setClosing(undefined)}
          onDone={() => {
            setClosing(undefined);
            onClosed();
          }}
        />
      )}
    </>
  );
}

function howOften(alert: Alert): string {
  if (alert.count === 1) return `Since ${formatDateTime(alert.first_at)}.`;
  return `It came up ${formatNumber(alert.count)} times, first on ${formatDateTime(alert.first_at)} and last on ${formatDateTime(alert.last_at)}.`;
}

function CloseDialog(props: { alert: Alert; onClose: () => void; onDone: () => void }) {
  const { alert, onClose, onDone } = props;
  const form = useForm({
    initial: { reason: '' },
    validate: (values) => ({ reason: values.reason.trim() ? null : 'Write a reason.' }),
    onSubmit: async (values) => {
      await unwrap(
        engine.POST('/api/v1/monitoring/alerts/{alert_id}/close', {
          params: { path: { alert_id: alert.id } },
          body: { reason: values.reason.trim() },
        }),
      );
      onDone();
    },
  });
  return (
    <Dialog open title="Close this alert" onClose={onClose}>
      <Form form={form} submitLabel="Close the alert" onCancel={onClose}>
        <p>
          {alert.title}. Closing it does not repair anything. When the problem comes up again, there
          is a new alert.
        </p>
        <TextAreaField
          label="Reason"
          hint="What you found or did. It is kept with the alert and in the activity log."
          maxLength={2000}
          {...form.field('reason')}
        />
      </Form>
    </Dialog>
  );
}

const columns: ReadonlyArray<Column<Alert>> = [
  { id: 'title', header: 'Alert', cell: (row) => row.title, grow: 2, minWidth: 14 },
  {
    id: 'count',
    header: 'Times',
    cell: (row) => formatNumber(row.count),
    align: 'end',
    minWidth: 5,
  },
  {
    id: 'closed',
    header: 'Closed',
    cell: (row) => formatDateTime(row.closed_at),
    minWidth: 12,
  },
  { id: 'by', header: 'By', cell: (row) => row.closed_by },
  { id: 'reason', header: 'Reason', cell: (row) => row.close_reason, grow: 2, minWidth: 14 },
];

export function ClosedAlerts({ alerts }: { alerts: readonly Alert[] }) {
  return (
    <Card title="Closed alerts">
      <DataTable
        label="Closed alerts"
        columns={columns}
        rows={alerts.filter((it) => !it.is_open)}
        rowId={(row) => row.id}
        whenEmpty={<EmptyState title="No alert was closed yet" />}
      />
    </Card>
  );
}

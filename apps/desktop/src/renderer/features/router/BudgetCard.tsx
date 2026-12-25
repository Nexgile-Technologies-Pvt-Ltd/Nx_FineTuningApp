/** The budgets that count for one agent. The screen “Costs” has all of them. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Card,
  Dialog,
  EmptyState,
  Form,
  Load,
  NumberField,
  Progress,
  parseNumber,
  StatusLabel,
  TextField,
  useForm,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../app/engine';
import { type Budget, budgetState } from './keys';
import { money } from './prices';
import type { Agent } from './words';

export function BudgetCard({ agent }: { agent: Agent }) {
  const [adding, setAdding] = useState(false);
  const { id, project_id: projectId, name } = agent.agent;
  const budgets = useRequest(
    async (signal) => {
      const { items } = await unwrap(engine.GET('/api/v1/cost/budgets', { signal }));
      // A budget for training only does not count for requests.
      const covers = items.filter((one) => one.spending !== 'training');
      return {
        own: covers.filter((one) => one.scope === 'agent' && one.scope_id === id),
        project: covers.filter((one) => one.scope === 'project' && one.scope_id === projectId),
      };
    },
    [id, projectId],
  );
  const hasOwn = budgets.status === 'ready' && budgets.data.own.length > 0;
  return (
    <Card
      title="Budget"
      actions={
        budgets.status === 'ready' &&
        !hasOwn && (
          <Button icon="add" onClick={() => setAdding(true)}>
            Set a budget
          </Button>
        )
      }
    >
      <Load
        state={budgets}
        loadingLabel="Loading the budgets"
        isEmpty={({ own, project }) => own.length + project.length === 0}
        whenEmpty={
          <EmptyState title="No budget yet">
            A mistake in a loop can cost a lot. With a budget, the gateway stops requests that cost
            money before the limit is passed. Models on this computer still answer.
          </EmptyState>
        }
      >
        {({ own, project }) => (
          <div className="nx-stack">
            {own.map((one) => (
              <Standing key={one.id} budget={one} title="For this agent" />
            ))}
            {project.map((one) => (
              <Standing key={one.id} budget={one} title="For the whole project" />
            ))}
            <p>
              <Link to="/cost?view=budgets">Change or remove budgets on the screen “Costs”</Link>
            </p>
          </div>
        )}
      </Load>
      <Dialog open={adding} title={`Budget of “${name}”`} onClose={() => setAdding(false)}>
        <BudgetForm
          agent={agent}
          onCancel={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            if (budgets.status !== 'loading') budgets.reload();
          }}
        />
      </Dialog>
    </Card>
  );
}

function Standing({ budget, title }: { budget: Budget; title: string }) {
  const { tone, words } = budgetState(budget);
  const period = budget.period === 'month' ? 'this month' : 'in all';
  const held = Number(budget.held.amount_micros) > 0;
  return (
    <div>
      <Progress
        label={`${title}: “${budget.name}”`}
        value={Math.min(budget.percent_used, 100) / 100}
      />
      <p>
        {money(budget.spent)} of {money(budget.limit)} spent {period}
        {held && `, and ${money(budget.held)} kept for work that is under way`}.{' '}
        <StatusLabel tone={tone}>{words}</StatusLabel>
      </p>
    </div>
  );
}

function BudgetForm(props: { agent: Agent; onSaved: () => void; onCancel: () => void }) {
  const { agent, onSaved, onCancel } = props;
  const form = useForm({
    initial: { limit: '', currency: 'USD' },
    validate: ({ limit, currency }) => ({
      limit: (parseNumber(limit) ?? -1) >= 0 ? null : 'Enter an amount of 0 or more.',
      currency: /^[A-Z]{3}$/.test(currency.trim()) ? null : 'Use three letters, such as USD.',
    }),
    onSubmit: async ({ limit, currency }) => {
      await unwrap(
        engine.POST('/api/v1/cost/budgets', {
          body: {
            name: agent.agent.name,
            scope: 'agent',
            scope_id: agent.agent.id,
            limit: String(parseNumber(limit)),
            currency: currency.trim(),
            period: 'month',
            when_reached: 'stop',
            switch_at_percent: 80,
            reason: '',
          },
        }),
      );
      onSaved();
    },
  });
  return (
    <Form form={form} submitLabel="Set the budget" onCancel={onCancel}>
      <p>
        When a request could pass this limit, the gateway takes a model that costs nothing extra, or
        it refuses the request. A new month starts at 00:00 UTC on the 1st.
      </p>
      <div className="nx-row">
        <NumberField label="Limit for each month" {...form.field('limit')} />
        <TextField label="Currency" maxLength={3} {...form.field('currency')} />
      </div>
    </Form>
  );
}

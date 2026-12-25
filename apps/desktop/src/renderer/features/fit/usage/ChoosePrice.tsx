/** Say which price in the price book belongs to a model name in the files. */
import { unwrap } from '@nexgile/api-client';
import {
  Button,
  Dialog,
  EmptyState,
  ErrorState,
  Load,
  type Problem,
  SelectField,
  toProblem,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import { engine } from '../../../app/engine';
import { labelOf, newest, usePriceBook } from '../prices';

export function ChoosePrice(props: {
  model: string;
  projectId: string;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [chosen, setChosen] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const prices = usePriceBook();
  const models = newest(prices.status === 'ready' ? prices.data.items : [], 'token');

  async function save() {
    const price = models.find((it) => it.id === chosen);
    if (!price) return;
    setBusy(true);
    setProblem(null);
    try {
      await unwrap(
        engine.PUT('/api/v1/fit/usage/prices', {
          body: {
            project_id: props.projectId,
            model: props.model,
            item: price.item,
            path: price.path,
          },
        }),
      );
      props.onChanged();
      props.onClose();
    } catch (error) {
      setProblem(toProblem(error));
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      title={`Price of “${props.model}”`}
      onClose={props.onClose}
      footer={
        <>
          <Button onClick={props.onClose}>Cancel</Button>
          <Button
            variant="primary"
            busy={busy}
            blockedReason={chosen ? null : 'Choose a price first.'}
            onClick={() => void save()}
          >
            Use this price
          </Button>
        </>
      }
    >
      <Load
        state={prices}
        loadingLabel="Loading the prices"
        isEmpty={() => models.length === 0}
        whenEmpty={<EmptyState title="The price book has no price for a model yet" />}
      >
        {() => (
          <div className="nx-stack">
            <p>
              The app uses it for every line of this project that names this model and does not give
              the spend. Is the price missing? <Link to="/pricing">Add it to the price book</Link>.
            </p>
            <SelectField<string>
              label="Price"
              placeholder="Choose a price"
              value={chosen}
              onChange={setChosen}
              options={models.map((price) => ({ value: price.id, label: labelOf(price) }))}
            />
            {problem && <ErrorState problem={problem} compact />}
          </div>
        )}
      </Load>
    </Dialog>
  );
}

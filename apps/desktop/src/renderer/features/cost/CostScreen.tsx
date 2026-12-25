/** Costs: added up, one by one, and the budgets. */
import { Button, PageHeader, SelectField, Tabs, TextField, Toolbar } from '@nexgile/ui';
import { useState } from 'react';
import { Budgets } from './Budgets';
import { Entries } from './Entries';
import { Totals } from './Totals';
import { ACTIVITIES, type Activity, PERIODS, type Period, periodRange } from './text';

type View = 'totals' | 'entries' | 'budgets';

/** One row of the totals that the user opened. */
export interface Chosen {
  label: string;
  filter: Record<string, string | boolean>;
}

export type CostQuery = Record<string, string | boolean>;

export function CostScreen() {
  const [view, setView] = useState<View>('totals');
  const [period, setPeriod] = useState<Period>('this_month');
  const [activity, setActivity] = useState<Activity | 'all'>('all');
  const [knownOn, setKnownOn] = useState('');
  const [chosen, setChosen] = useState<Chosen | null>(null);

  const query: CostQuery = {
    ...periodRange(period),
    ...(activity === 'all' ? {} : { activity }),
    // the whole day counts, in the time zone of the user
    ...(knownOn ? { known_at: new Date(`${knownOn}T23:59:59.999`).toISOString() } : {}),
    ...chosen?.filter,
  };

  return (
    <div className="nx-stack">
      <PageHeader title="Costs">
        What training, making examples, evaluation and answering requests cost, and for whom.
      </PageHeader>
      <Tabs<View>
        label="Views"
        active={view}
        onChange={setView}
        tabs={[
          { id: 'totals', label: 'Totals' },
          { id: 'entries', label: 'Single costs' },
          { id: 'budgets', label: 'Budgets' },
        ]}
      >
        {view === 'budgets' ? (
          <Budgets />
        ) : (
          <div className="nx-stack">
            <Toolbar label="Filters">
              <SelectField<Period>
                label="Period"
                value={period}
                onChange={setPeriod}
                options={PERIODS}
              />
              <SelectField<Activity | 'all'>
                label="Kind of work"
                value={activity}
                onChange={setActivity}
                options={[
                  { value: 'all', label: 'All kinds' },
                  ...(Object.keys(ACTIVITIES) as Activity[]).map((value) => ({
                    value,
                    label: ACTIVITIES[value],
                  })),
                ]}
              />
              <TextField
                label="As it was known on"
                optional
                type="date"
                value={knownOn}
                onChange={setKnownOn}
              />
              {chosen && (
                <Button icon="close" onClick={() => setChosen(null)}>
                  {`Only ${chosen.label}`}
                </Button>
              )}
            </Toolbar>
            {view === 'totals' ? (
              <Totals
                query={query}
                onOpen={(row) => {
                  setChosen(row);
                  setView('entries');
                }}
              />
            ) : (
              <Entries query={query} />
            )}
          </div>
        )}
      </Tabs>
    </div>
  );
}

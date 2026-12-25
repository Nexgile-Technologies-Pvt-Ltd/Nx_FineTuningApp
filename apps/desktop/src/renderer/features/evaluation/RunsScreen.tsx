/** Every run of a model line, over all its test sets. */
import { EmptyState, PageHeader } from '@nexgile/ui';
import { Link } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { RunList } from './RunList';
import { TradeOffs } from './TradeOffs';

export function RunsScreen({ query }: ScreenProps) {
  const line = query.get('line');
  return (
    <>
      <PageHeader
        title="Runs"
        trail={<Link to={line ? `/evaluation?line=${line}` : '/evaluation'}>Test sets</Link>}
      >
        Every time a model of this line answered a test set.
      </PageHeader>
      {line ? (
        <div className="nx-stack">
          <TradeOffs lineId={line} />
          <RunList lineId={line} />
        </div>
      ) : (
        <EmptyState title="Choose a model line first">
          Open a test set to see its runs, or open this page from a model line.
        </EmptyState>
      )}
    </>
  );
}

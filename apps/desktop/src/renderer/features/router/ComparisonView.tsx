/** What changes between two policies, in words. */
import { Notice, plural } from '@nexgile/ui';
import type { Comparison, Review } from './policy';

export function ComparisonView({ comparison }: { comparison: Comparison }) {
  const { moves, changes } = comparison;
  return (
    <div className="nx-stack">
      <section aria-label="What moves">
        <h3>What moves, by the tests and prices of today</h3>
        <Sentences list={moves} nothing="No request goes to another model." />
      </section>
      <section aria-label="What is written differently">
        <h3>What is written differently</h3>
        <Sentences list={changes} nothing="Nothing." />
      </section>
    </div>
  );
}

function Sentences(props: { list: ReadonlyArray<{ text: string }>; nothing: string }) {
  if (props.list.length === 0) return <p>{props.nothing}</p>;
  return (
    <ul>
      {props.list.map((item) => (
        <li key={item.text}>{item.text}</li>
      ))}
    </ul>
  );
}

export function Findings({ findings }: { findings: Review['findings'] }) {
  const problems = findings.filter((finding) => finding.level === 'problem');
  const warnings = findings.filter((finding) => finding.level === 'warning');
  if (findings.length === 0) {
    return <Notice tone="good" title="The check found nothing wrong." />;
  }
  return (
    <>
      {problems.length > 0 && (
        <Notice
          tone="bad"
          title={`${plural(problems.length, 'problem stops', 'problems stop')} this draft`}
        >
          <Sentences list={problems} nothing="" />
        </Notice>
      )}
      {warnings.length > 0 && (
        <Notice tone="warn" title="Good to know before you activate it">
          <Sentences list={warnings} nothing="" />
        </Notice>
      )}
    </>
  );
}

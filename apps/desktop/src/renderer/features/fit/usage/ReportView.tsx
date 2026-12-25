/** What an import counted, what it left out and why, and what its numbers rest on. */
import { Card, KeyValueList, Notice, plural } from '@nexgile/ui';
import type { Schemas } from '@nexgile/api-client';
import { lines, type Report, whole } from './text';

const MISSING: Record<string, string> = {
  requests: 'the number of requests',
  input_tokens: 'the input tokens',
  output_tokens: 'the output tokens',
  spend: 'the spend',
  task: 'the task',
  model: 'the model',
};

export function ReportView({ report }: { report: Report }) {
  const skipped = report.lines - report.counted;
  const missing = Object.entries(report.without).filter(([, count]) => count > 0);
  return (
    <div className="nx-stack">
      <Card title="What the file says">
        <KeyValueList
          items={[
            { label: 'Lines counted', value: `${whole(report.counted)} of ${whole(report.lines)}` },
            { label: 'Requests', value: whole(report.requests) },
            { label: 'Input tokens', value: whole(report.input_tokens) },
            { label: 'Output tokens', value: whole(report.output_tokens) },
            ...(Number(report.assumed_output_tokens) > 0
              ? [{ label: 'Output tokens, assumed', value: whole(report.assumed_output_tokens) }]
              : []),
            {
              label: 'Spend',
              value:
                Object.entries(report.spend)
                  .map(([currency, amount]) => `${amount} ${currency}`)
                  .join(' + ') || 'not in the file',
            },
          ]}
        />
      </Card>
      {skipped > 0 && (
        <Notice tone="warn" title={`${lines(skipped)} did not count.`}>
          <SkippedList skipped={report.skipped} />
        </Notice>
      )}
      {report.shared_days.map((shared) => (
        <Notice
          key={shared.file_name}
          tone="warn"
          title={`“${shared.file_name}” has use on ${plural(shared.days, 'day', 'days')} of this file too.`}
        >
          It names the same task, agent and model there. If both files count the same requests,
          remove one of them under “Files”.
        </Notice>
      ))}
      {(missing.length > 0 || report.assumptions.length > 0) && (
        <Card title="Good to know">
          <ul>
            {report.assumptions.map((text) => (
              <li key={text}>{text}</li>
            ))}
            {missing.map(([name, count]) => (
              <li key={name}>
                {lines(count)} {count === 1 ? 'does' : 'do'} not give {MISSING[name] ?? name}.
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}

export function SkippedList({ skipped }: { skipped: Array<Schemas['SkippedLinesView']> }) {
  return (
    <ul>
      {skipped.map((each) => (
        <li key={each.code}>
          {each.text}: {lines(each.count)}
          {each.lines.length > 0 &&
            `, ${each.count > each.lines.length ? 'the first are' : 'at'} ${each.lines.map((line) => whole(line)).join(', ')}`}
          {each.examples.length > 0 && ` (${each.examples.map((it) => `“${it}”`).join(', ')})`}.
        </li>
      ))}
    </ul>
  );
}

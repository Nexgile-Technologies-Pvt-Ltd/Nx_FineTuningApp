/** The guide with its examples, readable without a network. */
import {
  Button,
  Card,
  CodeView,
  EmptyState,
  ErrorState,
  Load,
  PageHeader,
  type Problem,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { useState } from 'react';
import { Link } from 'react-router';
import type { ScreenProps } from '../../app/feature';
import { saveFile } from '../../app/save-file';
import { ApiFrame } from './ApiFrame';
import { EXAMPLES, exampleText, GUIDE, guideText } from './files';
import { Markdown } from './Markdown';
import { zipOf } from './zip';

export function GuideScreen() {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function save() {
    setBusy(true);
    setProblem(null);
    try {
      const entries = await Promise.all(
        EXAMPLES.map(async (name) => ({ name, text: (await exampleText(name)) ?? '' })),
      );
      await saveFile('nx-api-examples.zip', zipOf(entries));
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ApiFrame
      active="/api/guide"
      actions={
        <Button icon="download" busy={busy} onClick={save}>
          Save the examples
        </Button>
      }
    >
      {problem && <ErrorState problem={problem} compact />}
      <Card>
        <div className="nx-stack">
          <Markdown text={guideText(GUIDE) ?? ''} />
        </div>
      </Card>
    </ApiFrame>
  );
}

/** One example, or another page of the guide. */
export function FileScreen({ params }: ScreenProps) {
  const name = params.file ?? '';
  const page = guideText(name);
  const example = useRequest(() => exampleText(name), [name]);
  return (
    <div className="nx-stack">
      <PageHeader
        title={page ? (/^# (.*)$/m.exec(page)?.[1] ?? name) : name.replace('examples/', '')}
        trail={<Link to="/api/guide">Guide to the API</Link>}
      />
      {page ? (
        <Card>
          <div className="nx-stack">
            <Markdown text={page} />
          </div>
        </Card>
      ) : (
        <Load state={example} loadingLabel="Opening the file">
          {(text) =>
            text === null ? (
              <EmptyState title="The guide has no such file">
                Go back to the guide and open one from there.
              </EmptyState>
            ) : (
              <CodeView label={name.replace('examples/', '')} text={text} />
            )
          }
        </Load>
      )}
    </div>
  );
}

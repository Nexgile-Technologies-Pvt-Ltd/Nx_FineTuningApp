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
import { saveablePackage } from './wheel';
import { zipOf } from './zip';

type Saveable = 'examples' | 'package';

async function allExamples() {
  const entries = await Promise.all(
    EXAMPLES.map(async (name) => ({ name, text: (await exampleText(name)) ?? '' })),
  );
  return { name: 'nx-api-examples.zip', content: zipOf(entries) };
}

export function GuideScreen() {
  const [busy, setBusy] = useState<Saveable | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function save(what: Saveable) {
    setBusy(what);
    setProblem(null);
    try {
      const { name, content } = await (what === 'package' ? saveablePackage() : allExamples());
      await saveFile(name, content);
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }

  return (
    <ApiFrame
      active="/api/guide"
      actions={
        <>
          <Button icon="download" busy={busy === 'examples'} onClick={() => save('examples')}>
            Save the examples
          </Button>
          <Button icon="download" busy={busy === 'package'} onClick={() => save('package')}>
            Save the Python package
          </Button>
        </>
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

/** A tuned version beside its base model, on this computer. A test, never a release (DSK-9). */
import { unwrap } from '@nexgile/api-client';
import {
  announce,
  Button,
  Card,
  EmptyState,
  ErrorState,
  Load,
  LoadingState,
  Notice,
  PageHeader,
  type Problem,
  SelectField,
  StatusLabel,
  TextAreaField,
  toProblem,
  useRequest,
} from '@nexgile/ui';
import { type ClipboardEvent, type KeyboardEvent, useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { engine } from '../../app/engine';
import type { ScreenProps } from '../../app/feature';
import { useFirstOpenPath } from '../../app/open-paths';
import './chat.css';
import { SaveCase, SaveExample } from './SaveDialogs';
import {
  ANSWERS,
  type Chat,
  type ChatAnswer,
  type ChatModel,
  type ChatTurn,
  copied,
  NOT_RELEASED,
  SIDES,
  type Side,
  STATES,
  speed,
} from './words';

/** The engine closes a chat that nobody asks for within five minutes. */
const LOOK_MS = { moving: 400, quiet: 10_000 };
const BOTH: readonly Side[] = ['tuned', 'base'];
const BLOCKED = { damaged: 'damaged', deleted: 'its files were deleted' };
const LENGTHS = [128, 512, 1024, 2048, 4096];

export function ChatScreen({ query, projectId = null }: ScreenProps) {
  const version = query.get('version');
  return version ? (
    <OpenChat key={version} versionId={version} />
  ) : (
    <ChooseVersion projectId={projectId} />
  );
}

function ChooseVersion({ projectId }: { projectId: string | null }) {
  const navigate = useNavigate();
  const [chosen, setChosen] = useState('');
  const versions = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/versions', {
          params: { query: { limit: 200, ...(projectId ? { project_id: projectId } : {}) } },
          signal,
        }),
      ),
    [projectId],
  );
  return (
    <>
      <PageHeader title="Test chat">
        Ask a trained version and its base model the same question, and compare the two answers.
      </PageHeader>
      <Load
        state={versions}
        loadingLabel="Loading model versions"
        isEmpty={({ items }) => items.length === 0}
        whenEmpty={
          <EmptyState title="No trained version yet">
            A version appears here as soon as a training run has finished.
          </EmptyState>
        }
      >
        {({ items }) => (
          <Card title="Which version do you want to try?">
            <SelectField
              label="Version"
              placeholder="Choose a version"
              value={chosen}
              onChange={setChosen}
              options={items.map((it) => ({
                value: it.id,
                label: `${it.line_name}, ${it.name} (${it.base_name})`,
                ...(it.health === 'ok' ? {} : { blockedReason: BLOCKED[it.health] }),
              }))}
            />
            <p>
              <Button
                variant="primary"
                blockedReason={chosen ? null : 'Choose a version first.'}
                onClick={() => navigate(`/serving/chat?version=${encodeURIComponent(chosen)}`)}
              >
                Start the test chat
              </Button>
            </p>
          </Card>
        )}
      </Load>
    </>
  );
}

/** Opens a chat for as long as the screen is there. Leaving the screen frees the memory. */
function useChat(versionId: string) {
  const [chat, setChat] = useState<Chat | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [round, setRound] = useState(0);

  // biome-ignore lint/correctness/useExhaustiveDependencies: a new round opens a new chat.
  useEffect(() => {
    let here = true;
    let id: string | null = null;
    setChat(null);
    setProblem(null);
    const close = (chatId: string) =>
      engine
        .DELETE('/api/v1/serving/chats/{chat_id}', { params: { path: { chat_id: chatId } } })
        // The engine also closes it by itself when nobody asks for it any more.
        .catch(() => undefined);
    unwrap(engine.POST('/api/v1/serving/chats', { body: { version_id: versionId } })).then(
      (made) => {
        id = made.id;
        if (here) setChat(made);
        else close(made.id);
      },
      (error) => here && setProblem(toProblem(error)),
    );
    return () => {
      here = false;
      if (id) close(id);
    };
  }, [versionId, round]);

  const isMoving =
    chat !== null &&
    (chat.is_writing || chat.tuned.state === 'starting' || chat.base.state === 'starting');
  const isGone = problem?.code === 'serving.chat_not_found';
  useEffect(() => {
    if (!chat || isGone) return;
    const timer = setTimeout(
      async () => {
        try {
          const path = { chat_id: chat.id };
          const fresh = await unwrap(
            engine.GET('/api/v1/serving/chats/{chat_id}', { params: { path } }),
          );
          setProblem(null);
          setChat((old) => (old?.id === fresh.id ? fresh : old));
        } catch (error) {
          setProblem(toProblem(error));
          setChat((old) => old && { ...old }); // So that it asks again.
        }
      },
      isMoving ? LOOK_MS.moving : LOOK_MS.quiet,
    );
    return () => clearTimeout(timer);
  }, [chat, isMoving, isGone]);

  return { chat, setChat, problem, isGone, again: () => setRound((now) => now + 1) };
}

function OpenChat({ versionId }: { versionId: string }) {
  const { chat, setChat, problem, isGone, again } = useChat(versionId);
  const version = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/registry/versions/{version_id}', {
          params: { path: { version_id: versionId } },
          signal,
        }),
      ),
    [versionId],
  );
  const wasWriting = useRef(false);
  const isWriting = chat?.is_writing ?? false;
  useEffect(() => {
    if (wasWriting.current && !isWriting) announce('Both answers have ended.');
    wasWriting.current = isWriting;
  }, [isWriting]);

  const line = version.status === 'ready' ? version.data.line_name : null;
  const name = chat?.tuned.name ?? 'the version';
  return (
    <div className="nx-stack">
      <PageHeader
        title={line && chat ? `Test chat: ${line}, ${chat.tuned.name}` : 'Test chat'}
        actions={<StatusLabel tone="warn">{NOT_RELEASED}</StatusLabel>}
        trail={<Link to="/serving/chat">Choose another version</Link>}
      >
        Both models run on this computer and get the same question. The chat is not saved. It ends
        when you leave this screen, and its memory is free again.
      </PageHeader>
      {!chat && !problem && <LoadingState label="Opening the chat" />}
      {!chat && problem && <ErrorState problem={problem} onRetry={again} />}
      {chat && isGone && (
        <Notice
          tone="warn"
          title="This chat has ended, and its memory is free again."
          action={<Button onClick={again}>Start a new chat</Button>}
        >
          You can still read and copy the answers below.
        </Notice>
      )}
      {chat && problem && !isGone && <ErrorState problem={problem} compact />}
      {chat && (
        <>
          {chat.is_training && (
            <Notice tone="warn" title="A training run uses this computer now.">
              The chat needs the same memory. Answers can be slow, and the run can stop when the
              memory is full.
            </Notice>
          )}
          {chat.one_by_one && (
            <Notice tone="info" title="Both models do not fit into memory at the same time.">
              They answer one after the other. Each question therefore takes longer.
            </Notice>
          )}
          <Card title="Models">
            <div className="sv-sides">
              {BOTH.map((side) => (
                <Model key={side} side={side} model={chat[side]} later={chat.one_by_one} />
              ))}
            </div>
          </Card>
          {chat.turns.map((turn, number) => (
            <Turn
              // The turns of a chat are only added, so the number stays the same.
              key={number}
              chat={chat}
              turn={turn}
              number={number}
              isGone={isGone}
              nameOf={(side) =>
                `${SIDES[side]} ${side === 'tuned' && line ? `${line}, ${name}` : chat[side].name}`
              }
            />
          ))}
          {!isGone && <Ask chat={chat} onChanged={setChat} />}
        </>
      )}
    </div>
  );
}

function Model({ side, model, later }: { side: Side; model: ChatModel; later: boolean }) {
  const { tone, word } = STATES[model.state];
  const waits = later && model.state === 'stopped';
  return (
    <article className="sv-side" aria-label={SIDES[side]}>
      <strong dir="auto">
        {SIDES[side]}: {model.name}
      </strong>
      <span>
        <StatusLabel tone={waits ? 'quiet' : tone}>
          {waits ? 'Loads when it is its turn' : word}
        </StatusLabel>{' '}
        {model.precision && `${model.precision} weights`}
      </span>
      {model.step && <span role="status">{model.step}…</span>}
      {model.state === 'failed' && (
        <Notice tone="bad" title={model.reason ?? 'The model did not start.'}>
          {model.next_step}
        </Notice>
      )}
      {(model.state === 'stopped' || model.state === 'sleeping') && !waits && (
        <span className="nx-hint">{model.reason} It starts again with your next question.</span>
      )}
    </article>
  );
}

interface TurnProps {
  chat: Chat;
  turn: ChatTurn;
  number: number;
  isGone: boolean;
  nameOf: (side: Side) => string;
}

function Turn({ chat, turn, number, isGone, nameOf }: TurnProps) {
  const firstOpen = useFirstOpenPath();
  const [saving, setSaving] = useState<'case' | 'example' | null>(null);
  const isOpen = BOTH.some((side) => ['waiting', 'writing'].includes(turn[side].state));

  return (
    <Card title={`Question ${number + 1}`}>
      <p className="sv-text sv-question" dir="auto">
        {turn.question}
      </p>
      <div className="sv-sides">
        {BOTH.map((side) => (
          <Answer key={side} side={side} name={nameOf(side)} answer={turn[side]} />
        ))}
      </div>
      {!isOpen && (
        <div className="sv-foot">
          {firstOpen('/evaluation') && (
            <Button size="small" onClick={() => setSaving('case')}>
              Save as test case
            </Button>
          )}
          {firstOpen('/datasets') && !isGone && (
            <Button size="small" onClick={() => setSaving('example')}>
              Save as training example
            </Button>
          )}
        </div>
      )}
      {saving === 'case' && (
        <SaveCase chat={chat} turn={turn} number={number} onClose={() => setSaving(null)} />
      )}
      {saving === 'example' && (
        <SaveExample chat={chat} turn={turn} number={number} onClose={() => setSaving(null)} />
      )}
    </Card>
  );
}

function Answer({ side, name, answer }: { side: Side; name: string; answer: ChatAnswer }) {
  const { tone, word } = ANSWERS[answer.state];

  /** Also what somebody marks and copies by hand says that it is a test. */
  function mark(event: ClipboardEvent) {
    const text = window.getSelection()?.toString();
    if (!text) return;
    event.clipboardData.setData('text/plain', copied(name, text));
    event.preventDefault();
  }

  async function copy() {
    await navigator.clipboard.writeText(copied(name, answer.text));
    announce('Copied, with the mark that it is a test.');
  }

  return (
    <article className="sv-side sv-answer" aria-label={`Answer: ${SIDES[side]}`}>
      <div className="sv-foot">
        <strong>{SIDES[side]}</strong>
        <StatusLabel tone={tone}>{word}</StatusLabel>
      </div>
      {answer.step && <span role="status">{answer.step}…</span>}
      {answer.text && (
        <p className="sv-text" dir="auto" onCopy={mark}>
          {answer.text}
        </p>
      )}
      {answer.state === 'failed' ? (
        <Notice tone="bad" title={answer.reason ?? 'The model did not answer.'}>
          {answer.next_step}
        </Notice>
      ) : (
        answer.reason && <span className="nx-hint">{answer.reason}</span>
      )}
      <div className="sv-foot">
        {speed(answer) && <span>{speed(answer)}</span>}
        {answer.text && (
          <Button size="small" variant="quiet" icon="copy" onClick={copy}>
            Copy
          </Button>
        )}
      </div>
    </article>
  );
}

function Ask({ chat, onChanged }: { chat: Chat; onChanged: (chat: Chat) => void }) {
  const [question, setQuestion] = useState('');
  const [instruction, setInstruction] = useState('');
  const [longest, setLongest] = useState('512');
  const [freedom, setFreedom] = useState('0');
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const place = useRef<HTMLFormElement>(null);
  const path = { chat_id: chat.id };
  const blocked = chat.is_writing
    ? 'Wait until both answers have ended, or stop them.'
    : question.trim()
      ? null
      : 'Write a question first.';

  async function act(work: () => Promise<Chat>) {
    setProblem(null);
    setBusy(true);
    try {
      onChanged(await work());
      return true;
    } catch (error) {
      setProblem(toProblem(error));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function ask() {
    if (blocked || busy) return;
    const asked = await act(() =>
      unwrap(
        engine.POST('/api/v1/serving/chats/{chat_id}/questions', {
          params: { path },
          body: {
            question,
            instruction: instruction.trim() || null,
            longest_answer: Number(longest),
            temperature: Number(freedom),
          },
        }),
      ),
    );
    if (asked) {
      setQuestion('');
      requestAnimationFrame(() => place.current?.scrollIntoView({ block: 'end' }));
    }
  }

  const stop = () =>
    act(() => unwrap(engine.POST('/api/v1/serving/chats/{chat_id}/stop', { params: { path } })));

  function send(event: KeyboardEvent) {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void ask();
    }
  }

  return (
    <Card title="Ask both models">
      <form
        ref={place}
        className="nx-stack"
        onSubmit={(event) => {
          event.preventDefault();
          void ask();
        }}
      >
        <TextAreaField
          label="Question"
          hint="Ctrl and Enter sends it, on a Mac Command and Enter."
          value={question}
          onChange={setQuestion}
          onKeyDown={send}
        />
        <details>
          <summary>Settings, the same for both models</summary>
          <div className="nx-stack sv-after">
            <TextAreaField
              label="Instruction (system prompt)"
              optional
              hint="Use the one from your training data, or the tuned version answers differently."
              rows={2}
              value={instruction}
              onChange={setInstruction}
            />
            <div className="sv-settings">
              <SelectField
                label="Longest answer"
                hint="An answer stops there, also in the middle of a sentence."
                value={longest}
                onChange={setLongest}
                options={LENGTHS.map((n) => ({ value: `${n}`, label: `${n} tokens` }))}
              />
              <SelectField
                label="Freedom of words (temperature)"
                hint="With 0, the same question gets the same answer."
                value={freedom}
                onChange={setFreedom}
                options={['0', '0.3', '0.7', '1'].map((value) => ({ value, label: value }))}
              />
            </div>
          </div>
        </details>
        {problem && <ErrorState problem={problem} compact />}
        <div className="sv-foot">
          <Button type="submit" variant="primary" busy={busy} blockedReason={blocked}>
            Ask both models
          </Button>
          {chat.is_writing && <Button onClick={stop}>Stop both answers</Button>}
        </div>
      </form>
    </Card>
  );
}

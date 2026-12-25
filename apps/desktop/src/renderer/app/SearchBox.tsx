/** One box that finds screens, and whatever the modules offer through `Feature.search`. */
import { Icon, toProblem } from '@nexgile/ui';
import { type KeyboardEvent, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import type { Feature, MenuEntry, SearchHit } from './feature';
import { useOpenProject } from './projects';

/** Long enough that a fast typist sends one question, not ten (proposed). */
const PAUSE_MS = 200;
const MOST_PER_KIND = 8;

interface Found {
  query: string;
  hits: readonly SearchHit[];
  /** The modules that could not answer. */
  failed: readonly string[];
}

async function ask(
  features: readonly Feature[],
  query: string,
  projectId: string | null,
  signal: AbortSignal,
): Promise<Found> {
  const failed: string[] = [];
  const answers = await Promise.all(
    features.map(async (feature) => {
      try {
        return (await feature.search?.(query, { projectId, signal })) ?? [];
      } catch (error) {
        if (!signal.aborted) failed.push(`${feature.module}: ${toProblem(error).detail}`);
        return [];
      }
    }),
  );
  return { query, hits: answers.flat(), failed };
}

export function SearchBox(props: { features: readonly Feature[]; entries: readonly MenuEntry[] }) {
  const { features, entries } = props;
  const id = useId();
  const navigate = useNavigate();
  const { projectId } = useOpenProject();
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState('');
  const [open, setOpen] = useState(false);
  const [found, setFound] = useState<Found | null>(null);
  const [active, setActive] = useState(0);
  const query = text.trim();

  useEffect(() => {
    const shortcut = (event: globalThis.KeyboardEvent) => {
      if (event.key.toLowerCase() !== 'k' || !(event.ctrlKey || event.metaKey)) return;
      if (event.altKey || event.shiftKey || document.querySelector('dialog[open]')) return;
      event.preventDefault();
      input.current?.focus();
      input.current?.select();
    };
    document.addEventListener('keydown', shortcut);
    return () => document.removeEventListener('keydown', shortcut);
  }, []);

  useEffect(() => {
    // What was found in one project is never shown in another.
    setFound(null);
    if (!query) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void ask(features, query, projectId, controller.signal).then((answer) => {
        if (!controller.signal.aborted) setFound(answer);
      });
    }, PAUSE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [features, query, projectId]);

  const groups = useMemo(() => {
    const wanted = query.toLocaleLowerCase();
    const screens = entries
      .filter((entry) => wanted && entry.label.toLocaleLowerCase().includes(wanted))
      .map((entry): SearchHit => ({ kind: 'Screen', label: entry.label, path: entry.path }));
    const kinds = new Map<string, SearchHit[]>();
    for (const hit of [...screens, ...(found?.hits ?? [])]) {
      const same = kinds.get(hit.kind) ?? [];
      if (same.length < MOST_PER_KIND) kinds.set(hit.kind, [...same, hit]);
    }
    let place = 0;
    return [...kinds].map(([kind, hits]) => ({
      kind,
      hits: hits.map((hit) => ({ hit, place: place++ })),
    }));
  }, [entries, found, query]);
  const all = groups.flatMap((group) => group.hits);
  const chosen = all[Math.min(active, all.length - 1)];
  const showing = open && query !== '';

  function close() {
    setOpen(false);
    setText('');
    setActive(0);
  }

  function go(hit: SearchHit) {
    close();
    input.current?.blur();
    navigate(hit.path);
  }

  function handleKeyDown(event: KeyboardEvent) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step && all.length > 0) {
      event.preventDefault();
      setOpen(true);
      setActive(((chosen?.place ?? 0) + step + all.length) % all.length);
    } else if (event.key === 'Enter' && showing && chosen) {
      event.preventDefault();
      go(chosen.hit);
    } else if (event.key === 'Escape' && text) {
      event.preventDefault();
      close();
    }
  }

  const mac = navigator.userAgent.includes('Mac');
  const state =
    found === null
      ? 'Searching'
      : all.length === 0
        ? `Nothing found for “${query}”`
        : `${all.length} found`;

  return (
    // The list closes when the focus leaves the box.
    <search className="app-search" onBlur={() => setOpen(false)}>
      <Icon name="search" />
      <input
        ref={input}
        type="text"
        role="combobox"
        aria-label="Search this project"
        aria-expanded={showing}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-activedescendant={showing && chosen ? `${id}-${chosen.place}` : undefined}
        aria-keyshortcuts={mac ? 'Meta+K' : 'Control+K'}
        placeholder={mac ? 'Search (⌘K)' : 'Search (Ctrl+K)'}
        autoComplete="off"
        spellCheck={false}
        value={text}
        onChange={(event) => {
          setText(event.target.value);
          setOpen(true);
          setActive(0);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={handleKeyDown}
      />
      {/* A press in the list must not take the focus out of the box. */}
      <div
        className="app-search-found"
        hidden={!showing}
        onPointerDown={(event) => event.preventDefault()}
      >
        <div id={`${id}-list`} role="listbox" aria-label="Found">
          {groups.map((group) => (
            // biome-ignore lint/a11y/useSemanticElements: a fieldset cannot be inside a listbox
            <div key={group.kind} role="group" aria-label={group.kind}>
              <div className="app-search-kind" aria-hidden="true">
                {group.kind}
              </div>
              {group.hits.map(({ hit, place }) => (
                // biome-ignore lint/a11y/useKeyWithClickEvents: the keys work in the box above
                <div
                  key={`${hit.path} ${hit.label}`}
                  id={`${id}-${place}`}
                  role="option"
                  tabIndex={-1}
                  aria-selected={place === chosen?.place}
                  className="app-search-hit"
                  onClick={() => go(hit)}
                >
                  <bdi>{hit.label}</bdi>
                  {hit.note && <span>{hit.note}</span>}
                </div>
              ))}
            </div>
          ))}
        </div>
        <p role="status">{showing ? state : ''}</p>
        {found && found.failed.length > 0 && (
          <p className="app-search-failed">Not everything was searched. {found.failed.join(' ')}</p>
        )}
      </div>
    </search>
  );
}

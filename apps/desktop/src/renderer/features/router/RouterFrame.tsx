/** The head that the screens of this module share. */
import { PageHeader, Tabs } from '@nexgile/ui';
import { type ReactNode, useEffect, useRef } from 'react';
import { useNavigate } from 'react-router';
import type { ScreenProps } from '../../app/feature';

const TABS = [
  { id: '/router', label: 'Agents' },
  { id: '/router/models', label: 'Models' },
  { id: '/router/policy', label: 'Policy' },
  { id: '/router/hard-cases', label: 'Hard cases' },
  { id: '/router/alerts', label: 'Alerts' },
  { id: '/router/moves', label: 'Moves' },
  { id: '/router/shadow', label: 'Shadow' },
  { id: '/router/router-model', label: 'Router model' },
  { id: '/router/prices', label: 'Prices' },
  { id: '/router/log', label: 'Log' },
] as const;

export type Place = (typeof TABS)[number]['id'];

/**
 * The frame does not say yet which project is open, so the address names it:
 * `/router?project=<id>`. The frame's own answer comes first as soon as it gives one.
 */
export function projectOf(props: ScreenProps & { projectId?: string | null }): string | null {
  return props.projectId ?? props.query.get('project');
}

/** Each part is a screen of its own, and the app puts the focus on the heading of a new screen. A
 * person who goes along the tabs with the arrow keys would then lose their place each time. */
let cameByTab = false;

function useFocusOnTab() {
  const frame = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!cameByTab) return;
    // After the app has moved the focus.
    const timer = setTimeout(() => {
      cameByTab = false;
      frame.current?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')?.focus();
    });
    return () => clearTimeout(timer);
  }, []);
  return frame;
}

export function RouterFrame(props: {
  active: Place;
  projectId: string | null;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  const frame = useFocusOnTab();
  const end = props.projectId ? `?project=${encodeURIComponent(props.projectId)}` : '';
  return (
    <div className="nx-stack" ref={frame}>
      <PageHeader title="Router" actions={props.actions}>
        Agents call one address on this computer. The router decides which model answers.
      </PageHeader>
      <Tabs
        label="Parts of the router"
        tabs={TABS}
        active={props.active}
        onChange={(place) => {
          cameByTab = place !== props.active;
          navigate(place + end);
        }}
      >
        <div className="nx-stack">{props.children}</div>
      </Tabs>
    </div>
  );
}

/** Call `action` again and again while the screen is shown. */
export function useEvery(seconds: number, action: (() => void) | null) {
  const latest = useRef(action);
  useEffect(() => {
    latest.current = action;
  });
  const active = action !== null;
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => latest.current?.(), seconds * 1000);
    return () => clearInterval(timer);
  }, [seconds, active]);
}

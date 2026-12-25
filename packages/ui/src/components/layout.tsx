import { useId, useRef, type KeyboardEvent, type ReactNode } from 'react';

import { cx } from '../lib/cx';

export interface PageHeaderProps {
  title: string;
  /** One sentence that says what the screen answers. */
  children?: ReactNode;
  /** The main button of the screen goes last. */
  actions?: ReactNode;
  /** Where the screen belongs, as links. */
  trail?: ReactNode;
}

export function PageHeader({ title, children, actions, trail }: PageHeaderProps) {
  return (
    <header className="nx-page-head">
      <div className="nx-page-head-text">
        {trail && <div className="nx-trail">{trail}</div>}
        {/* The app moves the focus here when another screen opens. */}
        <h1 tabIndex={-1} dir="auto">
          {title}
        </h1>
        {children && <div className="nx-page-head-note">{children}</div>}
      </div>
      {actions && <div className="nx-page-head-actions">{actions}</div>}
    </header>
  );
}

export interface CardProps {
  title?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}

export function Card({ title, actions, children, className }: CardProps) {
  const id = useId();
  return (
    <section className={cx('nx-card', className)} aria-labelledby={title ? id : undefined}>
      {(title || actions) && (
        <div className="nx-card-head">
          {title && (
            <h2 id={id} dir="auto">
              {title}
            </h2>
          )}
          {actions && <div className="nx-card-actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

/** Labels and values of one thing. A value that is not known says so in words. */
export function KeyValueList(props: { items: ReadonlyArray<{ label: string; value: ReactNode }> }) {
  return (
    <dl className="nx-key-values">
      {props.items.map((item) => (
        <div key={item.label}>
          <dt>{item.label}</dt>
          <dd dir="auto">{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Filters go in one row above everything they change. */
export function Toolbar(props: { label: string; children: ReactNode }) {
  return (
    <div className="nx-toolbar" role="group" aria-label={props.label}>
      {props.children}
    </div>
  );
}

export interface Tab<Id extends string> {
  id: Id;
  label: string;
  /** For example the number of rows behind the tab. */
  note?: string;
}

export interface TabsProps<Id extends string> {
  label: string;
  tabs: ReadonlyArray<Tab<Id>>;
  active: Id;
  onChange: (id: Id) => void;
  children: ReactNode;
}

export function Tabs<Id extends string>({
  label,
  tabs,
  active,
  onChange,
  children,
}: TabsProps<Id>) {
  const base = useId();
  const list = useRef<HTMLDivElement>(null);

  function handleKeyDown(event: KeyboardEvent) {
    const now = tabs.findIndex((tab) => tab.id === active);
    const rtl = getComputedStyle(event.currentTarget).direction === 'rtl';
    const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    let next = now;
    if (step !== 0) next = (now + (rtl ? -step : step) + tabs.length) % tabs.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = tabs.length - 1;
    else return;
    event.preventDefault();
    const tab = tabs[next];
    if (!tab) return;
    onChange(tab.id);
    list.current?.querySelectorAll<HTMLElement>('[role="tab"]')[next]?.focus();
  }

  return (
    <div className="nx-tabs">
      <div role="tablist" aria-label={label} ref={list} onKeyDown={handleKeyDown}>
        {tabs.map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            id={`${base}-${tab.id}`}
            aria-selected={tab.id === active}
            aria-controls={tab.id === active ? `${base}-panel` : undefined}
            tabIndex={tab.id === active ? 0 : -1}
            onClick={() => onChange(tab.id)}
          >
            {tab.label}
            {tab.note && <span className="nx-tab-note">{tab.note}</span>}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`${base}-panel`} aria-labelledby={`${base}-${active}`}>
        {children}
      </div>
    </div>
  );
}

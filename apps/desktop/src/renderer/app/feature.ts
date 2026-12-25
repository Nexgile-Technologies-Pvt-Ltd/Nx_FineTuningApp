import type { IconName } from '@nexgile/ui';
import type { ComponentType } from 'react';
import type { Right } from './rights';

/**
 * How a module adds its screens to the app.
 *
 * Put a file `feature.tsx` in `src/renderer/features/<module>/` with one
 * default export:
 *
 *   export default defineFeature({
 *     module: 'datasets',
 *     menu: [{ label: 'Datasets', icon: 'table', path: '/datasets', group: 'data' }],
 *     routes: [
 *       { path: '/datasets', title: 'Datasets', screen: DatasetsScreen },
 *       { path: '/datasets/:id', title: 'Dataset', screen: DatasetScreen },
 *     ],
 *   });
 *
 * The app finds the file by itself. You change nothing outside your folder. A
 * module that is turned off in its `module.toml` adds no menu entry and no route.
 */
export interface Feature {
  /** The module's name, as in docs/architecture.md, or `desktop`, which is always on. */
  module: string;
  menu?: readonly MenuEntry[];
  routes: readonly FeatureRoute[];
  /** Adds hits to the search box. Return only things of the given project. */
  search?: (query: string, scope: SearchScope) => Promise<readonly SearchHit[]>;
  /**
   * Shown in place of all screens when no workspace is open and `workspace_problem`
   * has this code. Works also while the module is switched off. `onSolved` loads
   * the status again.
   */
  problemScreens?: Readonly<Record<string, ComponentType<{ onSolved: () => void }>>>;
  /** One more part of "About" in the settings, with a heading of its own (`Card`). */
  about?: ComponentType;
  /** A small part at the right end of the top bar. */
  topBar?: ComponentType;
  /** Stands above every screen while it has something to say, such as the guide. Keep it short. */
  aboveScreens?: ComponentType;
}

/** The groups of the side menu, from top to bottom. */
export const MENU_GROUPS = [
  { id: 'home', label: 'Start' },
  { id: 'data', label: 'Data' },
  { id: 'models', label: 'Models' },
  { id: 'live', label: 'Live' },
  { id: 'money', label: 'Cost and fit' },
  { id: 'system', label: 'System' },
] as const;

export type MenuGroup = (typeof MENU_GROUPS)[number]['id'];

export interface MenuEntry {
  label: string;
  icon: IconName;
  path: string;
  group: MenuGroup;
  /** Lower numbers come first inside the group. 50 when left out. */
  order?: number;
  /** On the team server: shown only to people who have this right in some project, or for all. */
  needs?: Right;
}

export interface FeatureRoute {
  /**
   * Starts with a slash. A part that starts with a colon is a parameter:
   * "/datasets/:id". Start with your module's name, so that paths never clash.
   * Only the home screen has the path "/".
   */
  path: string;
  /** For the window title. The screen shows its own `PageHeader`. */
  title: string;
  screen: ComponentType<ScreenProps>;
}

export interface ScreenProps {
  /** The parameters of the path, by name. */
  params: Readonly<Record<string, string>>;
  /** What comes after the question mark. */
  query: URLSearchParams;
  /**
   * The project that is open, or null when there is none yet. Show and search
   * only things of this project. When the user opens another project, your
   * screen starts again from nothing, so no list of the old one can stay.
   *
   * A link to something in another project carries `?project=<id>`. The frame
   * then opens that project.
   *
   * The frame always passes it. It is optional only for your own tests.
   */
  projectId?: string | null;
}

export interface SearchScope {
  /** Null when no project is chosen. */
  projectId: string | null;
  signal: AbortSignal;
}

export interface SearchHit {
  /** For example "Dataset version". */
  kind: string;
  label: string;
  note?: string;
  path: string;
}

export function defineFeature(feature: Feature): Feature {
  return feature;
}

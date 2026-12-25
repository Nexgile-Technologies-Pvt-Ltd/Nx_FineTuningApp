/**
 * Playwright, in the version that the desktop app has. Import it from here: this folder is
 * not a package of the workspace, so Node does not find it by its name. The types are in
 * `playwright.d.mts`, and `paths` in `../tsconfig.json` says where those are.
 */
export * from '../../../apps/desktop/node_modules/@playwright/test/index.mjs';

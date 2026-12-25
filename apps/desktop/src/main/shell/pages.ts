/**
 * The few pages that have to work without the engine and without the React screens:
 * the start screen, "Something is wrong", the page after a screen crashed often, the small
 * window that shows the jobs, the diagnostics file, and the pages while the app saves the work
 * before it quits and while it installs another version.
 *
 * They are plain files in code, so that there is nothing to copy when the app is built.
 */
import { APP_NAME } from '../folders';
import { diagnosticsBody, diagnosticsScript, diagnosticsStyle } from './diagnostics';

export const SHELL_PATH = '/_shell/';
export const START_PAGE = `${SHELL_PATH}start.html`;
export const CRASHED_PAGE = `${SHELL_PATH}crashed.html`;
export const JOBS_PAGE = `${SHELL_PATH}jobs.html`;
export const CLOSING_PAGE = `${SHELL_PATH}closing.html`;
export const INSTALLING_PAGE = `${SHELL_PATH}installing.html`;
export const DIAGNOSTICS_PAGE = `${SHELL_PATH}diagnostics.html`;

const page = (
  title: string,
  body: string,
  script?: string,
  wide = false,
): string => `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${title}</title>
<link rel="stylesheet" href="${SHELL_PATH}shell.css">
${script ? `<script src="${script}" defer></script>\n` : ''}</head>
<body>
<main${wide ? ' class="wide"' : ''}>
${body}
</main>
</body>
</html>
`;

const css = `
:root {
  color-scheme: light dark;
  --back: #fbfaf8;
  --text: #23211e;
  --quiet: #5f5a52;
  --line: #d8d3ca;
  --accent: #1f5f8b;
  --on-accent: #ffffff;
}
@media (prefers-color-scheme: dark) {
  :root {
    --back: #1c1b19;
    --text: #edeae4;
    --quiet: #b3ada2;
    --line: #45413a;
    --accent: #8cc4ea;
    --on-accent: #10222f;
  }
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body {
  margin: 0;
  min-height: 100vh;
  display: grid;
  place-items: center;
  background: var(--back);
  color: var(--text);
  font: 16px/1.5 system-ui, "Segoe UI", sans-serif;
}
main { width: min(34rem, 100vw - 4rem); padding: 2rem 0; }
h1 { font-size: 1.5rem; line-height: 1.25; margin: 0 0 .75rem; }
p, ol { margin: 0 0 1rem; }
ol { padding-left: 1.5rem; }
li { margin-bottom: .25rem; }
.quiet { color: var(--quiet); }
.fixed { font-variant-numeric: tabular-nums; }
progress { width: 100%; height: .5rem; accent-color: var(--accent); margin-bottom: .75rem; }
button, a.button {
  display: inline-block;
  font: inherit;
  padding: .5rem 1rem;
  border: 1px solid var(--accent);
  border-radius: .375rem;
  background: var(--accent);
  color: var(--on-accent);
  text-decoration: none;
  cursor: pointer;
}
button.second { background: transparent; color: var(--accent); }
button:disabled { opacity: .55; cursor: default; }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 3px; }
code { overflow-wrap: anywhere; }
.small { font-size: .875rem; margin: -1rem -1rem 0; }
.small h1 { font-size: 1rem; }
.small ul { list-style: none; margin: 0 0 1rem; padding: 0; max-height: 5rem; overflow: auto; }
.small li { display: grid; grid-template-columns: 1fr auto; gap: 0 .5rem; }
.small li a { color: inherit; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.small li progress { grid-column: 1 / -1; margin: 0 0 .5rem; }
${diagnosticsStyle}`;

const startBody = `<section id="starting">
<h1>Starting ${APP_NAME}</h1>
<progress id="bar" aria-label="Start progress"></progress>
<p id="step" class="quiet" role="status">Starting the engine</p>
<p id="slow" class="quiet" hidden>This takes longer than usual. The first start after an install or an update is slower, because the computer checks each new file.</p>
</section>
<section id="failed" hidden>
<h1>Something is wrong</h1>
<p id="detail" role="alert"></p>
<p id="next"></p>
<ol id="steps" hidden></ol>
<p class="row"><button id="retry" type="button">Try again</button> <button id="diagnostics" class="second" type="button">Create a diagnostics file</button></p>
<p class="quiet">Your workspaces are not affected. Code: <code id="code"></code></p>
</section>`;

/** Runs in the window. Everything it shows goes in as text, never as HTML. */
const startScript = `'use strict'
const byId = (id) => document.getElementById(id)
const target = new URLSearchParams(location.search).get('then') || '/'

function show(state) {
  if (state.status === 'ready') {
    location.replace(target)
    return
  }
  const failed = state.status === 'failed'
  byId('starting').hidden = failed
  byId('failed').hidden = !failed
  if (failed) {
    const problem = state.problem || {}
    byId('detail').textContent = problem.detail || 'The engine did not start.'
    byId('next').textContent = problem.next_step || ''
    byId('code').textContent = problem.code || 'unknown'
    const steps = problem.steps || []
    byId('steps').hidden = steps.length === 0
    byId('steps').replaceChildren(...steps.map((text) => {
      const item = document.createElement('li')
      item.textContent = text
      return item
    }))
    document.title = 'Something is wrong'
    byId('retry').focus()
    return
  }
  document.title = 'Starting'
  const progress = state.progress
  const bar = byId('bar')
  if (progress && progress.total) {
    bar.max = progress.total
    bar.value = progress.done || 0
  } else {
    bar.removeAttribute('value')
  }
  const again = state.status === 'restarting' ? 'Starting the engine again' : 'Starting the engine'
  byId('step').textContent = progress ? progress.step : again
}

setTimeout(() => { byId('slow').hidden = false }, 10000)
byId('retry').addEventListener('click', () => window.nx.engine.retry())
byId('diagnostics').addEventListener('click', () => window.nx.diagnostics.open())
window.nx.engine.onState(show)
window.nx.engine.state().then(show)
`;

const crashedBody = `<h1>This screen keeps closing</h1>
<p>It stopped several times in a row, so the app no longer opens it by itself. Your work and your running jobs are not affected.</p>
<p class="row"><a class="button" href="/">Go to the home screen</a> <button id="diagnostics" class="second" type="button">Create a diagnostics file</button></p>`;

const crashedScript = `'use strict'
document.getElementById('diagnostics').addEventListener('click', () => window.nx.diagnostics.open())
`;

const closingBody = `<h1>Saving the work</h1>
<progress aria-label="Saving"></progress>
<p role="status">The app quits when every job has saved where it is. This can take a few minutes for a large model.</p>`;

const installingBody = `<h1>Installing another version</h1>
<progress aria-label="Installing"></progress>
<p role="status">The app closes and starts again by itself. This can take a few minutes. Your workspaces stay as they are.</p>`;

const jobsBody = `<section class="small">
<h1>Working in the background</h1>
<ul id="jobs" aria-label="Jobs"></ul>
<p id="none" class="quiet" role="status" hidden>No job is working.</p>
<p><a class="button" href="/">Open the app</a></p>
</section>`;

/** Runs in the small window. A title may come from a customer's file, so it goes in as text. */
const jobsScript = `'use strict'
const byId = (id) => document.getElementById(id)
const words = { queued: 'Waiting', paused: 'Paused', running: '' }

function row(job) {
  const item = document.createElement('li')
  const title = document.createElement('a')
  title.href = '/#' + (job.screen_path || '/?job=' + encodeURIComponent(job.id))
  title.textContent = job.title
  title.dir = 'auto'
  const state = document.createElement('span')
  state.className = 'quiet fixed'
  const total = Number(job.total || 0)
  const done = Number(job.done || 0)
  state.textContent = words[job.state] || (total > 0 ? Math.floor((100 * done) / total) + '%' : 'Working')
  item.append(title, state)
  if (job.state === 'running') {
    const bar = document.createElement('progress')
    bar.setAttribute('aria-label', job.title)
    if (total > 0) {
      bar.max = total
      bar.value = done
    }
    item.append(bar)
  }
  return item
}

async function load() {
  const answer = await window.nx.api.request({ path: '/api/v1/core/jobs', query: { state: 'active', limit: 20 } })
  if (!answer.ok) return
  const jobs = JSON.parse(new TextDecoder().decode(answer.body)).items
  byId('jobs').replaceChildren(...jobs.map(row))
  byId('none').hidden = jobs.length > 0
}

let waiting = false
function loadSoon() {
  if (waiting) return
  waiting = true
  setTimeout(() => { waiting = false; load() }, 1000)
}
window.nx.events.subscribe({ topics: ['jobs'] }, loadSoon, loadSoon)
window.nx.engine.onState(loadSoon)
load()
`;

export interface ShellFile {
  type: string;
  content: string;
}

const html = 'text/html; charset=utf-8';
const script = 'text/javascript; charset=utf-8';

export const shellFiles: Readonly<Record<string, ShellFile>> = {
  [START_PAGE]: { type: html, content: page('Starting', startBody, `${SHELL_PATH}start.js`) },
  [CRASHED_PAGE]: {
    type: html,
    content: page('Screen closed', crashedBody, `${SHELL_PATH}crashed.js`),
  },
  [JOBS_PAGE]: { type: html, content: page('Jobs', jobsBody, `${SHELL_PATH}jobs.js`) },
  [CLOSING_PAGE]: { type: html, content: page('Saving', closingBody) },
  [INSTALLING_PAGE]: { type: html, content: page('Installing', installingBody) },
  [DIAGNOSTICS_PAGE]: {
    type: html,
    content: page('Diagnostics file', diagnosticsBody, `${SHELL_PATH}diagnostics.js`, true),
  },
  [`${SHELL_PATH}crashed.js`]: { type: script, content: crashedScript },
  [`${SHELL_PATH}diagnostics.js`]: { type: script, content: diagnosticsScript },
  [`${SHELL_PATH}jobs.js`]: { type: script, content: jobsScript },
  [`${SHELL_PATH}start.js`]: { type: script, content: startScript },
  [`${SHELL_PATH}shell.css`]: { type: 'text/css; charset=utf-8', content: css },
};

/** Only a path inside the app may follow the start screen. */
export function safeRoute(route: string): string {
  return /^\/(?!\/|_shell\/)[^\\\p{Cc}]*$/u.test(route) ? route : '/';
}

export function startPageFor(route: string): string {
  return `${START_PAGE}?then=${encodeURIComponent(safeRoute(route))}`;
}

/** The screens have their paths after a "#", because the app opens as one page. */
export const screenAddress = (route: string): string => `/#${safeRoute(route)}`;

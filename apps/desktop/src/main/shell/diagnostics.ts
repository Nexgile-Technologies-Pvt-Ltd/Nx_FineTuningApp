/**
 * The page that shows each line of the diagnostics file before it is saved.
 *
 * It belongs to the pages that need neither the engine nor the React screens, because the file
 * matters most when one of them is broken.
 */
export const diagnosticsBody = `<h1>Diagnostics file</h1>
<p>With this file, support can see what is wrong. It holds no documents, no prompts, no names and no keys. Read it here, take out what you do not want to share, and save it. The app sends it to nobody. You decide who gets it.</p>
<p id="status" class="quiet" role="status">Collecting the facts</p>
<progress id="bar" aria-label="Collecting"></progress>
<section id="failed" hidden>
<p id="failure" role="alert"></p>
<p><button id="again" type="button">Try again</button></p>
</section>
<div id="sections"></div>
<div id="end" class="end" hidden>
<p id="result" role="status"></p>
<p id="problem" role="alert"></p>
<p class="row"><button id="save" type="button">Save the file</button> <button id="renew" class="second" type="button">Collect again</button></p>
</div>`;

/** Every line goes in as text, never as HTML. */
export const diagnosticsScript = `'use strict'
const byId = (id) => document.getElementById(id)
const file = window.nx.diagnostics
const chosen = new Set()

function make(tag, props, ...children) {
  const element = Object.assign(document.createElement(tag), props)
  element.append(...children)
  return element
}

function tell(result, problem) {
  byId('result').textContent = result
  byId('problem').textContent = problem
}

function chosenChanged() {
  byId('save').disabled = chosen.size === 0
  tell(chosen.size === 0 ? 'Nothing is left to save.' : '', '')
}

function show(section, page) {
  const id = 'section-' + section.name
  const text = make('pre', { tabIndex: 0, id: id + '-lines' })
  text.setAttribute('role', 'group')
  text.setAttribute('aria-label', 'Lines of ' + section.title)
  const place = make('span', { className: 'quiet fixed' })
  place.setAttribute('role', 'status')
  const older = make('button', { type: 'button', className: 'second', textContent: 'Lines before' })
  const newer = make('button', { type: 'button', className: 'second', textContent: 'Lines after' })
  const last = Math.max(0, Math.ceil(section.lines / page) - 1)
  let now = 0
  async function go(to) {
    const lines = await file.lines(section.name, to * page)
    now = to
    text.textContent = lines.join('\\n')
    text.scrollTop = 0
    // The keyboard must not lose its place when the button under it is switched off.
    if (now === 0 && document.activeElement === older) newer.focus()
    if (now === last && document.activeElement === newer) older.focus()
    older.disabled = now === 0
    newer.disabled = now === last
    const from = now * page
    place.textContent = section.lines === 0
      ? 'Nothing is in it.'
      : 'Lines ' + (from + 1).toLocaleString() + ' to ' + (from + lines.length).toLocaleString() + ' of ' + section.lines.toLocaleString()
  }
  older.addEventListener('click', () => go(now - 1))
  newer.addEventListener('click', () => go(now + 1))

  const box = make('input', { type: 'checkbox', checked: true, id: id + '-in' })
  const word = make('span', {}, 'In the file')
  const card = make('section', { className: 'card' })
  box.setAttribute('aria-describedby', id)
  box.addEventListener('change', () => {
    if (box.checked) chosen.add(section.name)
    else chosen.delete(section.name)
    word.textContent = box.checked ? 'In the file' : 'Not in the file'
    card.classList.toggle('out', !box.checked)
    chosenChanged()
  })
  chosen.add(section.name)
  card.setAttribute('aria-labelledby', id)
  card.append(
    make('div', { className: 'head' },
      make('h2', { id }, section.title),
      make('label', {}, box, ' ', word)),
    make('p', { className: 'quiet' }, section.about + ' File: ' + section.file),
    text,
  )
  const row = make('p', { className: 'row' }, place)
  if (last > 0) row.append(older, newer)
  card.append(row)
  // The newest lines are at the end of the log.
  return { card, ready: go(section.name === 'log' ? last : 0) }
}

async function collect() {
  byId('failed').hidden = true
  byId('end').hidden = true
  byId('bar').hidden = false
  byId('status').textContent = 'Collecting the facts'
  chosen.clear()
  tell('', '')
  try {
    const draft = await file.collect()
    const shown = draft.sections.map((section) => show(section, draft.page))
    await Promise.all(shown.map(({ ready }) => ready))
    byId('sections').replaceChildren(...shown.map(({ card }) => card))
    byId('status').textContent = 'This is everything that will be in the file.'
    byId('end').hidden = false
    chosenChanged()
  } catch {
    byId('sections').replaceChildren()
    byId('status').textContent = ''
    byId('failure').textContent = 'The facts could not be collected. Try again. If it does not help, start the app again.'
    byId('failed').hidden = false
  }
  byId('bar').hidden = true
}

byId('again').addEventListener('click', collect)
byId('renew').addEventListener('click', async () => {
  await collect()
  byId('sections').querySelector('input')?.focus()
})
byId('save').addEventListener('click', async () => {
  tell('', '')
  byId('save').disabled = true
  try {
    const { saved, problem } = await file.save([...chosen])
    if (saved) tell('The file is saved. The app sent it to nobody. Send it to support yourself.', '')
    else if (problem) tell('', problem.detail + ' ' + problem.next_step)
  } catch {
    tell('', 'The file was not saved. Collect the facts again, then save it.')
  }
  byId('save').disabled = chosen.size === 0
  byId('save').focus()
})
collect()
`;

export const diagnosticsStyle = `
.wide { width: min(60rem, 100vw - 3rem); }
.wide h2 { font-size: 1.125rem; line-height: 1.25; margin: 0; }
.card { border-top: 1px solid var(--line); padding: 1rem 0 .5rem; }
.card p { margin: 0 0 .5rem; }
.head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: .25rem 1rem; }
.head label { cursor: pointer; }
.head input { width: 1.125rem; height: 1.125rem; vertical-align: -.2em; accent-color: var(--accent); }
.row { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
pre {
  margin: 0 0 .5rem;
  padding: .75rem;
  max-height: 22rem;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: .375rem;
  font: .8125rem/1.5 ui-monospace, Consolas, Menlo, monospace;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.out pre { color: var(--quiet); border-style: dashed; }
.end { position: sticky; bottom: 0; padding: .75rem 0; background: var(--back); border-top: 1px solid var(--line); }
.end p { margin: 0 0 .5rem; }
.end p:empty { display: none; }
`;

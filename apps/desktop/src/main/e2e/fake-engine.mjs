/**
 * A made-up engine for the tests of the desktop app. It speaks the start protocol of
 * `engine/protocol.ts` and has a few routes under `/api/v1/fake/`. It needs only Node,
 * and it never runs in a packaged app.
 *
 *   node fake-engine.mjs [--behaviour=<name>] --mode desktop --data-dir <folder>
 */
import { spawn } from 'node:child_process'
import { appendFileSync, existsSync, readFileSync, writeFileSync } from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import readline from 'node:readline'

const args = process.argv.slice(2)
const option = (name) => {
  const joined = args.find((arg) => arg.startsWith(`--${name}=`))
  if (joined) return joined.slice(name.length + 3)
  const at = args.indexOf(`--${name}`)
  return at === -1 ? undefined : args[at + 1]
}
const behaviour = option('behaviour') ?? 'normal'
const dataFolder = option('data-dir') ?? '.'
const say = (message) => process.stdout.write(`${JSON.stringify(message)}\n`)

let token = ''
let server = null
const events = []
const streams = new Set()

const send = (response, status, value, type = 'application/json') => {
  response.writeHead(status, { 'content-type': type })
  response.end(JSON.stringify(value))
}

const problem = (response, status, code, detail, nextStep) =>
  send(response, status, { status, code, detail, next_step: nextStep }, 'application/problem+json')

const writeEvent = (response, event) =>
  response.write(`id: ${event.id}\nevent: ${event.topic}\ndata: ${JSON.stringify(event.data)}\n\n`)

function publish(topic, data) {
  const event = { id: String(events.length + 1), topic, data }
  events.push(event)
  for (const response of streams) writeEvent(response, event)
}

// Made-up jobs. Each one counts to 1000, ten steps a second, and survives a restart of the engine.
const jobsFile = path.join(dataFolder, 'jobs.json')
const jobs = new Map(existsSync(jobsFile) ? JSON.parse(readFileSync(jobsFile, 'utf8')) : [])
const saveJobs = () => writeFileSync(jobsFile, JSON.stringify([...jobs]))

function addJob(values) {
  const now = new Date().toISOString()
  const job = {
    kind: 'sample.count', state: 'running', project_id: null, screen_path: null, done: '0', total: '1000',
    note: null, seconds_left: null, seconds: 100, code: null, reason: null, next_step: null, can_pause: true,
    can_start_again: false, stopping: null, is_saved: true, created_at: now, started_at: now, finished_at: null,
    changed_at: now, ...values
  }
  jobs.set(job.id, job)
  changeJob(job, {})
}

function changeJob(job, values) {
  Object.assign(job, values)
  saveJobs()
  publish('jobs.changed', { id: job.id, state: job.state })
}

setInterval(() => {
  for (const job of jobs.values()) {
    if (job.state === 'queued') changeJob(job, { state: 'running' })
    if (job.state !== 'running') continue
    job.done = String(Number(job.done) + 1)
    publish('jobs.progress', { id: job.id, done: Number(job.done), total: 1000 })
  }
}, 100)

function answerJobs(request, response, url) {
  const [id, action] = url.pathname.split('/').slice(5)
  const active = ['running', 'queued', 'paused']
  if (!id) {
    const wanted = url.searchParams.get('state') === 'ended'
    const items = [...jobs.values()].filter((job) => active.includes(job.state) !== wanted)
    return send(response, 200, { items, next_cursor: null })
  }
  const job = jobs.get(id)
  if (!job) return problem(response, 404, 'not_found', 'There is no such job.', 'Look at the list.')
  if (action) {
    appendFileSync(path.join(dataFolder, 'job-calls.txt'), `${action} ${id}\n`)
    const code = { code: null, reason: null, next_step: null }
    if (action === 'pause') changeJob(job, { state: 'paused' })
    if (action === 'resume') changeJob(job, { state: 'queued', ...code })
    if (action === 'cancel') changeJob(job, { state: 'cancelled', finished_at: new Date().toISOString() })
  }
  return send(response, 200, job)
}

const readBody = async (request) => {
  const chunks = []
  for await (const chunk of request) chunks.push(chunk)
  return Buffer.concat(chunks)
}

async function answer(request, response) {
  const { port } = server.address()
  if (request.headers.authorization !== `Bearer ${token}` || request.headers.host !== `127.0.0.1:${port}`) {
    problem(response, 401, 'not_allowed', 'This engine works only for the app that started it.', 'Use the app.')
    return
  }
  const url = new URL(request.url, 'http://engine')
  if (/^\/api\/v1\/core\/jobs(\/|$)/.test(url.pathname)) {
    answerJobs(request, response, url)
    return
  }
  switch (url.pathname) {
    case '/api/v1/core/health':
      if (behaviour !== 'hangs-later' || Date.now() - startedAt < 500) send(response, 200, { status: 'ok' })
      return
    case '/api/v1/core/events': {
      response.writeHead(200, { 'content-type': 'text/event-stream' })
      response.write(': hello\n\n')
      const last = Number(request.headers['last-event-id'] ?? events.length)
      for (const event of events.slice(last)) writeEvent(response, event)
      streams.add(response)
      response.on('close', () => streams.delete(response))
      return
    }
    case '/api/v1/fake/echo': {
      const body = await readBody(request)
      const { method, headers } = request
      send(response, 200, {
        method,
        query: [...url.searchParams],
        headers: { ...headers, authorization: undefined },
        length: body.length,
        body: body.length > 4096 ? null : body.toString()
      })
      return
    }
    case '/api/v1/fake/text':
      send(response, 200, { text: (await readBody(request)).toString() })
      return
    case '/api/v1/fake/publish': {
      const { topic, data } = JSON.parse((await readBody(request)).toString())
      publish(topic, data)
      send(response, 200, {})
      return
    }
    case '/api/v1/fake/job': {
      const values = JSON.parse((await readBody(request)).toString())
      if (jobs.has(values.id)) changeJob(jobs.get(values.id), values)
      else addJob(values)
      send(response, 200, {})
      return
    }
    case '/api/v1/fake/drop-streams':
      for (const stream of streams) stream.destroy()
      send(response, 200, {})
      return
    case '/api/v1/fake/slow':
      request.on('close', () => appendFileSync(path.join(dataFolder, 'cancelled.txt'), 'cancelled\n'))
      return
    case '/api/v1/fake/error':
      problem(response, 409, 'example', 'A made-up error.', 'Do nothing.')
      return
    case '/api/v1/fake/file':
      response.writeHead(200, { 'content-type': 'application/octet-stream' })
      for (let part = 0; part < 64; part += 1) response.write(Buffer.alloc(64 * 1024, part))
      response.end()
      return
    case '/api/v1/fake/cut-file':
      response.writeHead(200, { 'content-length': '1000000' })
      response.write(Buffer.alloc(1000))
      setTimeout(() => response.destroy(), 50)
      return
    case '/api/v1/fake/crash':
      process.exit(3)
      return
    default:
      problem(response, 404, 'not_found', 'There is no such address.', 'Check the address.')
  }
}

async function stop() {
  // Stands for a write that has to finish before the engine may end.
  await new Promise((resolve) => setTimeout(resolve, behaviour === 'slow-stop' ? 700 : 20))
  if (jobs.size > 0) saveJobs()
  writeFileSync(path.join(dataFolder, 'stopped-cleanly.txt'), String(process.pid))
  process.exit(0)
}

const startedAt = Date.now()
appendFileSync(path.join(dataFolder, 'starts.txt'), `${process.pid}\n`)

if (behaviour === 'exits') {
  process.stderr.write('A made-up fault.\n')
  process.exit(7)
}

const input = readline.createInterface({ input: process.stdin })
input.on('line', (line) => {
  const message = JSON.parse(line)
  if (message.token) void begin(message)
  else if (message.command === 'shutdown' && behaviour !== 'ignores-stop') void stop()
})
input.on('close', () => {
  if (behaviour !== 'ignores-stop') void stop()
})
if (behaviour === 'ignores-stop') setInterval(() => {}, 1000)

async function begin(message) {
  token = message.token
  if (behaviour === 'refuses') {
    say({ event: 'failed', code: 'workspace_damaged', detail: 'A made-up reason.', next_step: 'Restore a copy.' })
    process.exit(4)
  }
  if (behaviour === 'silent') return
  if (behaviour === 'has-worker') {
    const worker = spawn(process.execPath, ['-e', 'setInterval(() => {}, 1000)'], { stdio: 'ignore' })
    writeFileSync(path.join(dataFolder, 'worker.txt'), String(worker.pid))
  }
  process.stdout.write('a stray line from a library\n')
  const steps = behaviour === 'slow-start' ? 12 : 1
  for (let done = 1; done <= steps; done += 1) {
    say({ event: 'progress', step: `Made-up step ${done}`, done, total: steps })
    if (behaviour === 'slow-start') await new Promise((resolve) => setTimeout(resolve, 1000))
  }
  server = http.createServer((request, response) => {
    answer(request, response).catch(() => response.destroy())
  })
  server.listen(0, '127.0.0.1', () => {
    const protocol = behaviour === 'other-protocol' ? 99 : 1
    say({ event: 'ready', protocol, port: server.address().port, version: '0.0.0-fake' })
  })
}

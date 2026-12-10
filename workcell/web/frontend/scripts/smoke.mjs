#!/usr/bin/env node
// The page in a browser against the backend in the sim: a sim server and `anvil-web serve --sim-server` on free ports, the sim
// chosen through the API, with a scratch home holding OPENARM_V2_BIMANUAL, its four sim cameras added on the Cameras page with the robot down, then
// every route loaded twice, the robot down and then up with its cameras open, the command center once more while an
// episode records, the one before it queued for auto-compress, and stopping it with a note, then the newest episode's
// Inspect from the Teleop list and from Data, its note rewritten, compressed, with the check before replaying it on the robot, and a burn-in from Settings, failing on
// any console error or uncaught exception.
//
//   pnpm build && pnpm smoke                       # the check
//   pnpm smoke --screenshots /tmp/shots            # and a PNG of every route in both states, at the box's 1133x744
//   pnpm smoke --route /info --up-only             # one route, the robot up
//
// Serves the build in dist/, so build first. Starts and stops only its own two processes.
import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { connect, createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseArgs } from 'node:util'

import { chromium } from 'playwright'

// The web app's own directory, which holds the backend wherever the web app is checked out.
const WEB = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const ROUTES = [
  '/',
  '/info',
  '/info?view=errors',
  '/cameras',
  '/data',
  '/setup',
  '/settings',
  '/settings?tab=workcell',
  '/settings?tab=quest',
  '/settings?tab=safety',
  '/settings?tab=collisions',
  '/settings?tab=checks',
  '/settings?tab=zeroing',
  '/settings?tab=burn-in',
  '/settings?tab=cameras',
  '/settings?tab=tuning',
  '/settings?tab=data',
  '/settings?tab=view',
  '/settings?tab=experimental',
  '/developer',
  '/developer?tab=sdk',
  '/developer?tab=api',
]
// The routes loaded again while an episode records: the ones that show it.
const RECORDING_ROUTES = ['/']
const WORKCELL = 'OPENARM_V2_BIMANUAL'
const CAMERAS = ['chest_cam', 'waist_cam', 'left_wrist_cam', 'right_wrist_cam']
// The box's touch screen, which the page is sized for first.
const VIEWPORT = { width: 1133, height: 744 }
// A narrow window, which still has to show the e-stop.
const NARROW = { width: 400, height: 800 }
// Ports the owner's own sim (7447) and backend (8026) never sit in.
const SIM_PORTS = [7500, 7599]
const BACKEND_PORTS = [8100, 8199]
// An interpreter importing the SDK, and the sim loading meshes, on a cold cache.
const STARTUP_TIMEOUT_MS = 120_000
// How long a route has to show the robot's phase, which needs the stream: the page is up and talking.
const ROUTE_TIMEOUT_MS = 15_000
// How far the way out of full screen may sit from the way in, the page's padding around a view.
const FULLSCREEN_SHIFT_PX = 16
// How long the cameras get to draw before a screenshot.
const SETTLE_MS = 2000

const { values: args } = parseArgs({
  options: {
    screenshots: { type: 'string' },
    route: { type: 'string', multiple: true },
    'up-only': { type: 'boolean', default: false },
  },
})

async function freePort([low, high]) {
  for (let port = low; port <= high; port++) {
    const free = await new Promise((done) => {
      const server = createServer()
      server.once('error', () => done(false))
      server.listen(port, '127.0.0.1', () => server.close(() => done(true)))
    })
    if (free) return port
  }
  throw new Error(`no free port in ${low}-${high}`)
}

const started = []

function start(name, command, env) {
  console.log(`starting ${name}: ${command.join(' ')}`)
  // Its own process group, so stopping it stops uv's child with it and nothing else; Windows, which has none, stops the
  // tree with taskkill instead, and would give a detached child a console window of its own.
  const child = spawn(command[0], command.slice(1), {
    cwd: WEB,
    env,
    detached: process.platform !== 'win32',
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  const log = []
  for (const stream of [child.stdout, child.stderr]) stream.on('data', (chunk) => log.push(chunk.toString()))
  child.on('exit', (code) => {
    if (!child.stopping) console.error(`${name} exited with ${code}:\n${log.join('').slice(-4000)}`)
  })
  started.push({ name, child })
  return child
}

async function stopAll() {
  for (const { name, child } of started.reverse()) {
    if (child.exitCode !== null) continue
    child.stopping = true
    const exited = new Promise((done) => child.once('exit', done))
    if (process.platform === 'win32') {
      // A console program on Windows cannot be asked to stop, only ended.
      spawn('taskkill', ['/pid', String(child.pid), '/t', '/f'])
      await exited
      continue
    }
    process.kill(-child.pid, 'SIGTERM')
    const timedOut = await Promise.race([exited.then(() => false), sleep(30_000).then(() => true)])
    if (timedOut) {
      console.error(`${name} did not stop on SIGTERM; killing it`)
      process.kill(-child.pid, 'SIGKILL')
    }
  }
}

const sleep = (ms) => new Promise((done) => setTimeout(done, ms))

async function api(base, method, path, body) {
  const reply = await fetch(`${base}/api/v1${path}`, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await reply.text()
  if (!reply.ok) throw new Error(`${method} ${path} answered ${reply.status}: ${text}`)
  return text ? JSON.parse(text) : null
}

function listening(port) {
  return new Promise((done) => {
    const socket = connect(port, '127.0.0.1')
    socket.once('connect', () => {
      socket.destroy()
      done(true)
    })
    socket.once('error', () => done(false))
  })
}

async function waitFor(what, check) {
  const deadline = Date.now() + STARTUP_TIMEOUT_MS
  for (;;) {
    try {
      const value = await check()
      if (value) return value
    } catch {
      // not yet
    }
    if (Date.now() > deadline) throw new Error(`${what} did not happen within ${STARTUP_TIMEOUT_MS / 1000} s`)
    await sleep(250)
  }
}

// Where the first route visited drew the bar's global controls, which every other route must match.
let globalsAt = null

async function visit(browser, base, route, state, act = null) {
  const page = await browser.newPage({ viewport: VIEWPORT })
  const problems = []
  page.on('console', (message) => {
    if (message.type() !== 'error') return
    // A refused API call is the browser's log of a reply the page shows itself.
    if (message.text().startsWith('Failed to load resource') && message.location().url.includes('/api/')) return
    problems.push(`console: ${message.text()}`)
  })
  page.on('pageerror', (error) => problems.push(`exception: ${error.message}`))
  await page.goto(`${base}${route}`)
  try {
    await page.getByTestId('phase').waitFor({ timeout: ROUTE_TIMEOUT_MS })
  } catch {
    problems.push(`no robot phase in the header within ${ROUTE_TIMEOUT_MS / 1000} s: the stream did not reach the page`)
  }
  // The controls every bar ends with sit in one place on every page, so moving between pages moves none of them.
  const globals = await page
    .getByTestId('global-controls')
    .boundingBox({ timeout: ROUTE_TIMEOUT_MS })
    .catch(() => null)
  const where = globals === null ? 'missing' : `${globals.x},${globals.y} ${globals.width}x${globals.height}`
  globalsAt ??= { route, where }
  if (where !== globalsAt.where) {
    problems.push(`the bar's global controls are at ${where}, on ${globalsAt.route} at ${globalsAt.where}`)
  }
  const estop = await eStopCovered(page)
  if (estop !== null) problems.push(estop)
  if (act !== null) {
    try {
      await act(page)
    } catch (error) {
      problems.push(`${state}: ${error.message}`)
    }
  }
  if (args.screenshots) {
    await sleep(SETTLE_MS)
    const name = `${state}${route === '/' ? '-home' : route.replaceAll('/', '-')}.png`
    await page.screenshot({ path: join(args.screenshots, name) })
  }
  await page.close()
  console.log(`${problems.length ? '✗' : '✓'} ${state} ${route}`)
  for (const problem of problems) console.log(`    ${problem}`)
  return problems.length
}

/** Why the header's e-stop could not be pressed on `page` as it stands, `null` where it can: off screen, or drawn over. */
async function eStopCovered(page) {
  const estop = page.getByTestId('global-controls').locator('[data-estop]')
  const box = await estop.boundingBox({ timeout: ROUTE_TIMEOUT_MS }).catch(() => null)
  if (box === null) return 'no e-stop in the bar'
  const { width, height } = page.viewportSize()
  if (box.x < 0 || box.y < 0 || box.x + box.width > width || box.y + box.height > height) {
    return `the e-stop is at ${box.x},${box.y}, off the ${width}x${height} screen`
  }
  const onTop = await estop.evaluate((button) => {
    const box = button.getBoundingClientRect()
    const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)
    return hit !== null && button.contains(hit) && getComputedStyle(button).pointerEvents !== 'none'
  })
  return onTop ? null : 'something is drawn over the e-stop, or takes its clicks'
}

// The view a tab shows edge to edge in full screen, by its path.
const FULLSCREEN_VIEWS = {
  '/': '[data-testid="cameras"], [data-testid="keyboard-drive"], [data-testid="sim-view"]',
  '/cameras': '[data-testid="cameras"]',
}

/** A tab taken to full screen: alone, Control's or Cameras' view edge to edge, and the way back where the way in was. */
async function fullscreen(page) {
  const enter = await page
    .getByRole('button', { name: 'Full screen', exact: true })
    .boundingBox({ timeout: ROUTE_TIMEOUT_MS })
  await page.getByRole('button', { name: 'Full screen', exact: true }).click()
  const leave = await page.getByRole('button', { name: 'Leave full screen' }).boundingBox({ timeout: ROUTE_TIMEOUT_MS })
  // Inside the view it fills the screen with, so off by no more than the page's padding the view loses.
  if (Math.abs(enter.x + enter.width - (leave.x + leave.width)) > FULLSCREEN_SHIFT_PX) {
    throw new Error(`full screen is left at x ${leave.x}, entered at x ${enter.x}`)
  }
  if ((await page.getByTestId('global-controls').count()) > 0) throw new Error('full screen still shows the bar')
  const pathname = new URL(page.url()).pathname
  if (!(pathname in FULLSCREEN_VIEWS)) return
  const view = await page.locator(FULLSCREEN_VIEWS[pathname]).boundingBox()
  const { width, height } = page.viewportSize()
  if (view.width !== width || view.height !== height) {
    throw new Error(`${pathname}'s view fills ${view.width}x${view.height} of the ${width}x${height} screen`)
  }
}

/** `route` in a narrow window, where the bar wraps rather than push the e-stop off the screen. */
async function narrow(browser, base, route) {
  const page = await browser.newPage({ viewport: NARROW })
  await page.goto(`${base}${route}`)
  const covered = await eStopCovered(page)
  await page.close()
  console.log(`${covered === null ? '✓' : '✗'} narrow ${route}`)
  if (covered !== null) console.log(`    ${covered}`)
  return covered === null ? 0 : 1
}

async function main() {
  const simPort = await freePort(SIM_PORTS)
  const backendPort = await freePort(BACKEND_PORTS)
  const home = mkdtempSync(join(tmpdir(), 'anvil-web-smoke-'))
  const env = {
    ...process.env,
    HOME: home,
    // Where Windows reads the home from; its uv cache is under LOCALAPPDATA, which the scratch home leaves alone.
    USERPROFILE: home,
    ...(process.platform === 'win32'
      ? {}
      : { UV_CACHE_DIR: process.env.UV_CACHE_DIR ?? join(process.env.HOME, '.cache/uv') }),
  }
  const base = `http://127.0.0.1:${backendPort}`
  if (args.screenshots) mkdirSync(args.screenshots, { recursive: true })
  let failures = 0
  try {
    start(
      'sim',
      ['uv', 'run', '--project', 'backend', 'anvil-robotics', 'sim', '--listen', `127.0.0.1:${simPort}`],
      env
    )
    // From the backend's environment, which carries the sim in its anvil and which anvil-web runs from next; anvil-web
    // connects to the sim once, as it starts.
    await waitFor('sim listening', () => listening(simPort))
    start(
      'anvil-web',
      [
        'uv',
        'run',
        '--project',
        'backend',
        'anvil-web',
        'serve',
        '--host',
        '127.0.0.1',
        '--port',
        String(backendPort),
        '--sim-server',
        `127.0.0.1:${simPort}`,
      ],
      env
    )
    await waitFor('anvil-web answering', () => api(base, 'GET', '/system'))
    const page = await (await fetch(`${base}/`)).text()
    if (page.includes('not built')) throw new Error('anvil-web has no frontend build to serve; run pnpm build first')

    await api(base, 'PUT', '/robot/sim', { sim: true })
    await api(base, 'PUT', '/workcell', await api(base, 'GET', `/workcell/presets/${WORKCELL}`))
    // Every route loaded as itself: the setup guide would otherwise open in place of the command center at /.
    await api(base, 'PATCH', '/preferences', { setup_guide: { hidden: true } })

    const routes = args.route ?? ROUTES
    const browser = await chromium.launch()
    try {
      // A sim's cameras are its robot's camera links, which the page offers before the robot is ever up.
      failures += await visit(browser, base, '/settings?tab=cameras', 'pick', async (page) => {
        for (const name of CAMERAS) {
          await page
            .getByRole('button', { name: `Add ${name}, rendered by the sim` })
            .click({ timeout: ROUTE_TIMEOUT_MS })
        }
        await page.getByRole('button', { name: 'Save cameras to the workcell' }).click()
        await page.getByText('Saved to the workcell.').waitFor({ timeout: ROUTE_TIMEOUT_MS })
        const saved = (await api(base, 'GET', '/workcell')).cameras.map((camera) => camera.link).sort()
        if (JSON.stringify(saved) !== JSON.stringify([...CAMERAS].sort())) {
          throw new Error(`the workcell saved cameras on ${saved.join(', ') || 'no link'}, not ${CAMERAS.join(', ')}`)
        }
      })
      if (!args['up-only']) {
        for (const route of routes) failures += await visit(browser, base, route, 'down')
      }
      console.log('bringing the robot up in the sim, and its cameras')
      await api(base, 'POST', '/robot')
      const opened = (await api(base, 'POST', '/cameras')).map((camera) => camera.name)
      if (opened.length !== CAMERAS.length) throw new Error(`the sim opened ${opened.join(', ') || 'no camera'}`)
      for (const route of routes) failures += await visit(browser, base, route, 'up')
      // A dialog over the page, which takes every click outside it but the e-stop's, and stays open through one.
      failures += await visit(browser, base, '/', 'dialog', async (page) => {
        await page.getByRole('button', { name: /^Change robot & control/ }).click({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('dialog').waitFor({ timeout: ROUTE_TIMEOUT_MS })
        const covered = await eStopCovered(page)
        if (covered !== null) throw new Error(`over a dialog, ${covered}`)
        // Hidden from the dialog's accessibility tree with the rest of the page, so found by what it is.
        const estop = page.getByTestId('global-controls').locator('[data-estop]')
        await estop.click()
        await estop.filter({ hasText: 'Release' }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
        if (!(await page.getByRole('dialog').isVisible())) throw new Error('pressing the e-stop closed the dialog')
        await estop.click()
        await page
          .getByRole('dialog', { name: 'Release the e-stop?' })
          .getByRole('button', { name: 'Release', exact: true })
          .click({ timeout: ROUTE_TIMEOUT_MS })
        await estop.filter({ hasText: 'E-stop' }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
        if (!(await page.getByRole('dialog').isVisible())) throw new Error('releasing the e-stop closed the dialog')
      })
      // The motors' details from the robot view's list, and from one of its motors that motor's own.
      failures += await visit(browser, base, '/info', 'motors', async (page) => {
        await page.getByRole('button', { name: /^Motors\s*Live/ }).click({ timeout: ROUTE_TIMEOUT_MS })
        const details = page.getByRole('dialog', { name: 'Motors' })
        await details.getByRole('button', { name: /^Left arm J1:/ }).click({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('dialog', { name: 'Left arm · J1' }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
      })
      for (const route of ['/', '/settings']) failures += await narrow(browser, base, route)
      for (const route of ['/', '/cameras', '/info'])
        failures += await visit(browser, base, route, 'fullscreen', fullscreen)
      // Attached, for the on-screen controls, which need the robot homed.
      await api(base, 'PATCH', '/preferences', { driver: 'keyboard' })
      await api(base, 'POST', '/robot/home')
      await waitFor('the robot homed', async () => (await api(base, 'GET', '/robot')).homed)
      await api(base, 'PUT', '/driver', { name: 'keyboard' })
      failures += await visit(browser, base, '/', 'keyboard')
      await api(base, 'DELETE', '/driver')
      await api(base, 'PATCH', '/preferences', { driver: null })
      console.log('recording an episode, then another with auto-compress on, for the pages that show one under way')
      await api(base, 'POST', '/recording', {})
      await waitFor('the episode recording', async () => (await api(base, 'GET', '/recording')).recording)
      await api(base, 'DELETE', '/recording', { discard: false })
      await api(base, 'POST', '/recording', {})
      await waitFor('the episode recording', async () => (await api(base, 'GET', '/recording')).recording)
      // On only while recording, which it steps aside for, so the first episode stays queued.
      await api(base, 'PATCH', '/preferences', { auto_compress: true })
      for (const route of routes.filter((one) => RECORDING_ROUTES.includes(one))) {
        failures += await visit(browser, base, route, 'recording', async (page) => {
          await page.getByText('Queued', { exact: true }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
        })
      }
      await api(base, 'PATCH', '/preferences', { auto_compress: false })
      // Stopped from the page as a success, with a note saying why, which its file then holds.
      failures += await visit(browser, base, '/', 'stopped', async (page) => {
        await page.getByLabel('Note', { exact: true }).fill('picked on the second try', { timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('button', { name: 'Success', exact: true }).click()
        await page.getByRole('button', { name: 'Start recording' }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
        const [newest] = (await api(base, 'GET', '/episodes')).sort((a, b) =>
          b.recorded_at.localeCompare(a.recorded_at)
        )
        if (newest.outcome !== 'success' || newest.note !== 'picked on the second try')
          throw new Error(
            `the episode stopped from the page reads ${newest.outcome}, note ${JSON.stringify(newest.note)}`
          )
      })
      failures += await visit(browser, base, '/', 'inspect', async (page) => {
        const row = page
          .getByTestId('episodes')
          .getByRole('link', { name: /^Inspect episode #\d+$/ })
          .first()
        // Its row holds its shares and its length side by side, none drawn over another.
        const overflowing = await row.evaluate(
          (button) =>
            [...button.querySelectorAll('*')]
              .filter((part) => part.scrollWidth > part.clientWidth)
              .map((part) => `"${part.textContent}" is ${part.scrollWidth} px in ${part.clientWidth}`),
          null,
          { timeout: ROUTE_TIMEOUT_MS }
        )
        if (overflowing.length) throw new Error(`the episode's row overflows: ${overflowing.join('; ')}`)
        // Its Inspect page, stepped to the episode before and back.
        await row.click({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('link', { name: 'Previous episode' }).click({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('link', { name: 'Next episode' }).click({ timeout: ROUTE_TIMEOUT_MS })
        await page
          .getByRole('img', { name: /joint angles/ })
          .first()
          .waitFor({ timeout: ROUTE_TIMEOUT_MS })
        // Compressed from Inspect: confirmed, then shown as compressed once the backend's worker says it is done.
        await page.getByRole('button', { name: 'Compress', exact: true }).click({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('button', { name: 'Compress for good' }).click()
        await page
          .getByTestId('episode-line')
          .getByText(/, compressed$/)
          .waitFor({ timeout: 4 * ROUTE_TIMEOUT_MS })
        // Replaying it on the robot, checked before anything moves; the robot is not homed, so the check refuses.
        await page.getByRole('button', { name: 'Replay on robot' }).click({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('button', { name: 'Check', exact: true }).click({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByTestId('replay-check').waitFor({ timeout: ROUTE_TIMEOUT_MS })
      })
      // The list after it: the episode compressed beside the one left as recorded.
      failures += await visit(browser, base, '/', 'compressed', async (page) => {
        await page
          .getByTestId('episodes')
          .getByText('Compressed', { exact: true })
          .waitFor({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByTestId('episodes').getByText('Saved', { exact: true }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
      })
      failures += await visit(browser, base, '/data', 'saved', async (page) => {
        const listed = page.getByTestId('data-episodes')
        await listed.getByText('Compressed', { exact: true }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
        await listed.getByText('Saved', { exact: true }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
      })
      failures += await visit(browser, base, '/data', 'inspect', async (page) => {
        await page
          .getByRole('link', { name: /^Inspect episode #\d+$/ })
          .first()
          .click({ timeout: ROUTE_TIMEOUT_MS })
        await page
          .getByRole('img', { name: /joint angles/ })
          .first()
          .waitFor({ timeout: ROUTE_TIMEOUT_MS })
        // Its note rewritten, in its file.
        await page.getByRole('button', { name: /^(Add|Edit) note$/ }).click()
        await page.getByLabel('Note', { exact: true }).fill('the gripper slipped')
        await page.getByLabel('Note', { exact: true }).press('Enter')
        await page
          .getByTestId('episode-outcome')
          .getByText('the gripper slipped')
          .waitFor({ timeout: ROUTE_TIMEOUT_MS })
        const notes = (await api(base, 'GET', '/episodes')).map((episode) => episode.note)
        if (!notes.includes('the gripper slipped')) throw new Error(`no episode's file holds the note, only ${notes}`)
        // Annotated: one pinned where the scrubber stands, at the start, and one on the whole episode, then the pinned
        // one removed.
        const annotations = page.getByRole('region', { name: 'Annotations' })
        await annotations.getByLabel('Annotation key').fill('grasp')
        await annotations.getByLabel('Annotation value').fill('slipped')
        await annotations.getByRole('button', { name: 'Add annotation at 0:00.0' }).click()
        await annotations.getByRole('button', { name: 'Go to 0:00.0' }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
        await annotations.getByLabel('Annotation key').fill('task')
        await annotations.getByLabel('Whole episode').check()
        await annotations.getByRole('button', { name: 'Add annotation', exact: true }).click()
        await annotations.getByText('Episode', { exact: true }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
        await annotations.getByRole('button', { name: 'Remove grasp' }).click()
        await annotations.getByRole('button', { name: 'Go to 0:00.0' }).waitFor({ state: 'detached' })
        const said = await Promise.all(
          (await api(base, 'GET', '/episodes')).map(({ session, index }) =>
            api(base, 'GET', `/episodes/${session}/${index}/annotations`).then(JSON.stringify)
          )
        )
        if (!said.includes(JSON.stringify([{ key: 'task', value: '', t_s: null }])))
          throw new Error(`no episode's file says what was left, only ${said.join(', ')}`)
      })
      // Deleted from the Teleop list in two clicks, as from Data: its trash, then the confirmation.
      failures += await visit(browser, base, '/', 'deleted', async (page) => {
        const rows = page.getByTestId('episodes').getByRole('link', { name: /^Inspect episode #\d+$/ })
        await rows.first().waitFor({ timeout: ROUTE_TIMEOUT_MS })
        const before = await rows.count()
        await page
          .getByTestId('episodes')
          .getByRole('button', { name: /^Delete episode #\d+$/ })
          .first()
          .click()
        await page.getByRole('button', { name: 'Delete permanently' }).click()
        await rows.nth(before - 1).waitFor({ state: 'detached', timeout: ROUTE_TIMEOUT_MS })
      })
      failures += await visit(browser, base, '/settings?tab=burn-in', 'burning', async (page) => {
        // A burn-in from the page: started, confirmed, running, then stopped and back at rest.
        await page.getByRole('button', { name: 'Start burn-in' }).click({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('button', { name: 'Start', exact: true }).click()
        await page.getByRole('button', { name: 'Stop, back to rest' }).waitFor({ timeout: ROUTE_TIMEOUT_MS })
        await page.getByRole('button', { name: 'Stop, back to rest' }).click()
        await page.getByText(/^Last burn-in/).waitFor({ timeout: 4 * ROUTE_TIMEOUT_MS })
      })
    } finally {
      await browser.close()
    }
  } finally {
    await stopAll()
    rmSync(home, { recursive: true, force: true })
  }
  if (args.screenshots) console.log(`screenshots in ${args.screenshots}`)
  if (failures) {
    console.error(`${failures} problem(s)`)
    process.exit(1)
  }
  console.log('smoke passed')
}

main().catch(async (error) => {
  console.error(error)
  await stopAll()
  process.exit(1)
})

import assert from 'node:assert/strict'
import { spawn as realSpawn } from 'node:child_process'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import {
  getRunLockPath,
  parseDockerBoundPort,
  parseExplicitPort,
  resolveRunContext,
  setupE2ERun,
  teardownE2ERun,
} from './dockerLifecycle.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const frontendDirReal = path.resolve(__dirname, '..')

function makeMockHarness(initialContainers = {}, opts = {}) {
  const containers = new Map(Object.entries(initialContainers))
  const dockerCalls = []
  const killedPids = []
  const spawnCalls = []
  let seq = 0
  let dynamicPortSeq = 49100

  const execFileSync = (cmd, args) => {
    if (cmd === 'docker') {
      dockerCalls.push([...args])
      const sub = args[0]
      if (sub === 'create') {
        seq += 1
        const nameIdx = args.indexOf('--name')
        const name = nameIdx >= 0 ? args[nameIdx + 1] : `ctr_${seq}`
        const managedIdx = args.indexOf('repomind.e2e.managed=true')
        const runLabel = args.find((a) => String(a).startsWith('repomind.e2e.run_id=')) || ''
        const runId = runLabel.split('=')[1] || ''
        const pubIdx = args.indexOf('-p')
        const pubSpec = pubIdx >= 0 ? String(args[pubIdx + 1]) : '127.0.0.1:0:5432'
        const reqPort = Number(pubSpec.split(':')[1] || '0')
        const boundPort = reqPort > 0 ? reqPort : ++dynamicPortSeq
        const id = `${seq.toString(16).padStart(12, '0')}${'a'.repeat(52)}`
        containers.set(id, {
          id,
          name,
          managed: managedIdx >= 0 ? 'true' : '',
          runId,
          running: false,
          pgPort: boundPort,
        })
        return `${id}\n`
      }
      if (sub === 'start') {
        const c = containers.get(args[1])
        if (!c) throw new Error(`No such container: ${args[1]}`)
        if (typeof opts.onDockerStart === 'function') {
          opts.onDockerStart(c, dockerCalls)
        }
        c.running = true
        return ''
      }
      if (sub === 'port') {
        const c = containers.get(args[1])
        if (!c) throw new Error(`No such container: ${args[1]}`)
        return `127.0.0.1:${c.pgPort}\n`
      }
      if (sub === 'exec') {
        return '1'
      }
      if (sub === 'inspect') {
        const target = args[args.length - 1]
        const entry =
          containers.get(target) ||
          Array.from(containers.values()).find((c) => c.name === target)
        if (!entry) {
          const err = new Error(`Error: No such object: ${target}`)
          err.stderr = `Error: No such object: ${target}`
          throw err
        }
        return `${entry.id}|${entry.managed}|${entry.runId}\n`
      }
      if (sub === 'rm') {
        const id = args[args.length - 1]
        if (!containers.has(id)) {
          const err = new Error(`Error: No such container: ${id}`)
          err.stderr = err.message
          throw err
        }
        containers.delete(id)
        return id
      }
    }
    return ''
  }

  let nextPid = 9000
  const spawn = (cmd, args, spawnOpts = {}) => {
    const pid = ++nextPid
    const env = spawnOpts.env || {}
    spawnCalls.push({ pid, cmd, args, env })
    const child = new EventEmitter()
    child.pid = pid
    child.exitCode = null

    if (typeof opts.onSpawn === 'function') {
      const handled = opts.onSpawn({ pid, cmd, args, env, child, spawnCalls })
      if (handled === true) return child
    }

    const proxyPortFile = env.E2E_PROXY_PORT_FILE
    const backendPortFile = env.E2E_BACKEND_PORT_FILE
    const isProxy = args.some((a) => String(a).endsWith('static-proxy.mjs'))
    const isBackend = args.some((a) => String(a).endsWith('phase12_e2e_server.py'))

    if (isProxy && proxyPortFile) {
      const req = Number(env.E2E_FRONTEND_PORT || '0')
      const port = req > 0 ? req : ++dynamicPortSeq
      fs.writeFileSync(proxyPortFile, JSON.stringify({ port, runId: env.E2E_RUN_ID || '' }), 'utf-8')
    } else if (isBackend && backendPortFile) {
      const req = Number(env.E2E_BACKEND_PORT || '0')
      const port = req > 0 ? req : ++dynamicPortSeq
      fs.writeFileSync(backendPortFile, JSON.stringify({ port, runId: env.E2E_RUN_ID || '' }), 'utf-8')
    }

    return child
  }

  const processObj = {
    platform: 'linux',
    execPath: process.execPath,
    env: {},
    kill(pid) {
      killedPids.push(pid)
    },
  }

  return { containers, dockerCalls, killedPids, spawnCalls, execFileSync, spawn, processObj }
}

test('pre-existing and other-run containers are never removed; only owned container is removed', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'p12-lifecycle-'))
  const preExistingId = '111111111111' + 'b'.repeat(52)
  const otherRunId = '222222222222' + 'c'.repeat(52)

  const h = makeMockHarness({
    [preExistingId]: {
      id: preExistingId,
      name: 'repomind_pg16_phase12_e2e',
      managed: '',
      runId: '',
      running: true,
      pgPort: 5432,
    },
    [otherRunId]: {
      id: otherRunId,
      name: 'repomind_pg16_p12_other_run',
      managed: 'true',
      runId: 'other_run_999',
      running: true,
      pgPort: 5433,
    },
  })

  h.processObj.env = {
    REPOMIND_E2E_RUN_ID: 'run_alpha_01',
    REPOMIND_E2E_STATE_FILE: path.join(tmpDir, 'state-alpha.json'),
  }

  const fetchMock = async (url) => ({
    status: 200,
    headers: new Headers({ 'x-repomind-e2e-run-id': 'run_alpha_01' }),
    text: async () => JSON.stringify({ status: 'ok', database: { status: 'connected' }, url }),
  })

  const state = await setupE2ERun(
    {
      frontendDir: tmpDir,
      backendDir: tmpDir,
      e2eDir: tmpDir,
      stateDir: tmpDir,
      skipBuild: true,
    },
    {
      execFileSync: h.execFileSync,
      spawn: h.spawn,
      fetch: fetchMock,
      processObj: h.processObj,
    },
  )

  try {
    assert.equal(state.runId, 'run_alpha_01')
    assert.ok(state.pgPort > 0 && state.backendPort > 0 && state.frontendPort > 0)
    const createCall = h.dockerCalls.find((c) => c[0] === 'create')
    assert.ok(createCall.includes('127.0.0.1:0:5432'), 'PG must bind dynamically on 127.0.0.1:0')
    assert.ok(fs.existsSync(state.runLockPath), 'Exclusive run lock file must exist while active')
    assert.ok(h.containers.has(preExistingId), 'Pre-existing container must stay untouched')
    assert.ok(h.containers.has(otherRunId), 'Other run container must stay untouched')
    assert.ok(h.containers.has(state.containerId), 'Owned container must exist after setup')
    assert.equal(
      h.dockerCalls.filter((c) => c[0] === 'rm').length,
      0,
      'Setup must never blindly run docker rm before creation',
    )

    const teardownRes = await teardownE2ERun(
      { stateFilePath: h.processObj.env.REPOMIND_E2E_STATE_FILE, expectedRunId: 'run_alpha_01' },
      { execFileSync: h.execFileSync, processObj: h.processObj },
    )
    assert.equal(teardownRes.status, 'cleaned')
    assert.equal(teardownRes.removedContainerId, state.containerId)
    assert.equal(h.containers.has(state.containerId), false)
    assert.equal(h.containers.has(preExistingId), true)
    assert.equal(h.containers.has(otherRunId), true)
    assert.equal(fs.existsSync(state.runLockPath), false, 'Owned run lock released on teardown')
    assert.deepEqual(h.killedPids.sort(), [state.backendPid, state.proxyPid].sort())

    const secondRes = await teardownE2ERun(
      { stateFilePath: h.processObj.env.REPOMIND_E2E_STATE_FILE, expectedRunId: 'run_alpha_01' },
      { execFileSync: h.execFileSync, processObj: h.processObj },
    )
    assert.equal(secondRes.status, 'no_state')
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('missing, malformed, or mismatched-run state file never triggers destructive docker rm', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'p12-badstate-'))
  const foreignId = '333333333333' + 'd'.repeat(52)
  const h = makeMockHarness({
    [foreignId]: {
      id: foreignId,
      name: 'repomind_pg16_p12_foreign',
      managed: 'true',
      runId: 'foreign_run',
      running: true,
      pgPort: 5434,
    },
  })

  try {
    const resMissing = await teardownE2ERun(
      { stateFilePath: path.join(tmpDir, 'nonexistent.json'), expectedRunId: 'run_missing' },
      { execFileSync: h.execFileSync, processObj: h.processObj },
    )
    assert.equal(resMissing.status, 'no_state')
    assert.equal(h.dockerCalls.length, 0)

    const badPath = path.join(tmpDir, 'malformed.json')
    fs.writeFileSync(badPath, '{not valid json', 'utf-8')
    const resMalformed = await teardownE2ERun(
      { stateFilePath: badPath, expectedRunId: 'run_bad' },
      { execFileSync: h.execFileSync, processObj: h.processObj },
    )
    assert.equal(resMalformed.status, 'invalid_state')
    assert.equal(h.dockerCalls.length, 0)

    const spoofPath = path.join(tmpDir, 'spoof.json')
    fs.writeFileSync(
      spoofPath,
      JSON.stringify({ runId: 'my_run_1234', containerId: foreignId }),
      'utf-8',
    )
    await assert.rejects(
      () =>
        teardownE2ERun(
          { stateFilePath: spoofPath, expectedRunId: 'my_run_1234' },
          { execFileSync: h.execFileSync, processObj: h.processObj },
        ),
      /Ownership verification refused removal/,
    )
    assert.equal(h.containers.has(foreignId), true)
    assert.equal(fs.existsSync(spoofPath), true, 'Diagnostics/state preserved when cleanup fails')
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('partial setup failure removes only the partially created container and preserves others', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'p12-partial-'))
  const existingId = '444444444444' + 'e'.repeat(52)
  const h = makeMockHarness({
    [existingId]: {
      id: existingId,
      name: 'repomind_pg16_phase12_e2e',
      managed: '',
      runId: '',
      running: true,
      pgPort: 5432,
    },
  })
  h.processObj.env = {
    REPOMIND_E2E_RUN_ID: 'partial_fail_run',
    REPOMIND_E2E_STATE_FILE: path.join(tmpDir, 'partial-state.json'),
  }

  const failingExec = (cmd, args) => {
    if (cmd === 'docker' && args[0] === 'exec' && args.some((a) => String(a).includes('CREATE DATABASE'))) {
      throw new Error('Simulated DB creation failure')
    }
    return h.execFileSync(cmd, args)
  }

  try {
    await assert.rejects(
      () =>
        setupE2ERun(
          {
            frontendDir: tmpDir,
            backendDir: tmpDir,
            e2eDir: tmpDir,
            stateDir: tmpDir,
            skipBuild: true,
          },
          {
            execFileSync: failingExec,
            spawn: h.spawn,
            processObj: h.processObj,
          },
        ),
      /Simulated DB creation failure/,
    )
    assert.equal(h.containers.size, 1, 'Partially created container must be cleaned up')
    assert.ok(h.containers.has(existingId), 'Pre-existing container must stay intact')
    assert.equal(
      fs.existsSync(h.processObj.env.REPOMIND_E2E_STATE_FILE),
      false,
      'State file cleaned after successful partial rollback',
    )
    assert.equal(
      fs.existsSync(getRunLockPath('partial_fail_run', tmpDir)),
      false,
      'Run lock cleaned after successful partial rollback',
    )
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('reused REPOMIND_E2E_RUN_ID and pre-existing state file are rejected without touching existing run', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'p12-collision-'))
  const h = makeMockHarness()

  h.processObj.env = {
    REPOMIND_E2E_RUN_ID: 'shared_run_01',
    REPOMIND_E2E_STATE_FILE: path.join(tmpDir, 'shared-state.json'),
  }
  const fetchMock = async () => ({
    status: 200,
    headers: new Headers({ 'x-repomind-e2e-run-id': 'shared_run_01' }),
    text: async () => JSON.stringify({ status: 'ok', database: { status: 'connected' } }),
  })

  try {
    const activeState = await setupE2ERun(
      {
        frontendDir: tmpDir,
        backendDir: tmpDir,
        e2eDir: tmpDir,
        stateDir: tmpDir,
        skipBuild: true,
      },
      { execFileSync: h.execFileSync, spawn: h.spawn, fetch: fetchMock, processObj: h.processObj },
    )

    // 1. Reused run ID against a different state file path must still fail on run lock without removing anything.
    const dupHarness = makeMockHarness()
    dupHarness.processObj.env = {
      REPOMIND_E2E_RUN_ID: 'shared_run_01',
      REPOMIND_E2E_STATE_FILE: path.join(tmpDir, 'other-state-path.json'),
    }
    await assert.rejects(
      () =>
        setupE2ERun(
          {
            frontendDir: tmpDir,
            backendDir: tmpDir,
            e2eDir: tmpDir,
            stateDir: tmpDir,
            skipBuild: true,
          },
          {
            execFileSync: dupHarness.execFileSync,
            spawn: dupHarness.spawn,
            fetch: fetchMock,
            processObj: dupHarness.processObj,
          },
        ),
      /already active or locked/,
    )
    assert.equal(dupHarness.dockerCalls.length, 0, 'Must fail before calling docker')
    assert.equal(fs.existsSync(activeState.runLockPath), true, 'Original run lock must remain untouched')
    assert.equal(fs.existsSync(path.join(tmpDir, 'shared-state.json')), true, 'Original state file untouched')
    assert.equal(h.containers.has(activeState.containerId), true, 'Original container untouched')

    // 2. Fresh run ID attempting to overwrite pre-existing foreign state file must fail cleanly and free ONLY its own lock.
    const foreignStatePath = path.join(tmpDir, 'foreign-state.json')
    const foreignSentinel = JSON.stringify({ runId: 'foreign_owner', containerId: 'deadbeef'.repeat(8) })
    fs.writeFileSync(foreignStatePath, foreignSentinel, 'utf-8')

    const collisionHarness = makeMockHarness()
    collisionHarness.processObj.env = {
      REPOMIND_E2E_RUN_ID: 'fresh_loser_run',
      REPOMIND_E2E_STATE_FILE: foreignStatePath,
    }
    await assert.rejects(
      () =>
        setupE2ERun(
          {
            frontendDir: tmpDir,
            backendDir: tmpDir,
            e2eDir: tmpDir,
            stateDir: tmpDir,
            skipBuild: true,
          },
          {
            execFileSync: collisionHarness.execFileSync,
            spawn: collisionHarness.spawn,
            fetch: fetchMock,
            processObj: collisionHarness.processObj,
          },
        ),
      /already exists/,
    )
    assert.equal(collisionHarness.dockerCalls.length, 0)
    assert.equal(fs.readFileSync(foreignStatePath, 'utf-8'), foreignSentinel, 'Foreign state file untouched')
    assert.equal(
      fs.existsSync(getRunLockPath('fresh_loser_run', tmpDir)),
      false,
      'Rejected runner must release its newly created run lock when state file claim fails',
    )

    await teardownE2ERun(
      { stateFilePath: path.join(tmpDir, 'shared-state.json'), expectedRunId: 'shared_run_01' },
      { execFileSync: h.execFileSync, processObj: h.processObj },
    )
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('concurrent setup collisions and concurrent teardowns stay isolated and single-execution', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'p12-concurrent-'))
  const h = makeMockHarness()

  try {
    const fetchForRun = (expectedRun) => async () => ({
      status: 200,
      headers: new Headers({ 'x-repomind-e2e-run-id': expectedRun }),
      text: async () => JSON.stringify({ status: 'ok', database: { status: 'connected' } }),
    })

    // Concurrent runs with distinct run IDs isolate completely.
    const procA = { ...h.processObj, env: { REPOMIND_E2E_RUN_ID: 'concurrent_a_01' } }
    const procB = { ...h.processObj, env: { REPOMIND_E2E_RUN_ID: 'concurrent_b_02' } }
    const [stateA, stateB] = await Promise.all([
      setupE2ERun(
        { frontendDir: tmpDir, backendDir: tmpDir, e2eDir: tmpDir, stateDir: tmpDir, skipBuild: true },
        { execFileSync: h.execFileSync, spawn: h.spawn, fetch: fetchForRun('concurrent_a_01'), processObj: procA },
      ),
      setupE2ERun(
        { frontendDir: tmpDir, backendDir: tmpDir, e2eDir: tmpDir, stateDir: tmpDir, skipBuild: true },
        { execFileSync: h.execFileSync, spawn: h.spawn, fetch: fetchForRun('concurrent_b_02'), processObj: procB },
      ),
    ])

    assert.notEqual(stateA.containerId, stateB.containerId)
    assert.notEqual(stateA.runLockPath, stateB.runLockPath)
    assert.equal(h.containers.size, 2)

    // Concurrent teardowns for run A remove container A at most once without error.
    const [td1, td2] = await Promise.all([
      teardownE2ERun(
        { stateFilePath: procA.env.REPOMIND_E2E_STATE_FILE, expectedRunId: 'concurrent_a_01' },
        { execFileSync: h.execFileSync, processObj: procA },
      ),
      teardownE2ERun(
        { stateFilePath: procA.env.REPOMIND_E2E_STATE_FILE, expectedRunId: 'concurrent_a_01' },
        { execFileSync: h.execFileSync, processObj: procA },
      ),
    ])
    const statuses = [td1.status, td2.status].sort()
    assert.deepEqual(statuses, ['cleaned', 'no_state'])
    assert.equal(h.dockerCalls.filter((c) => c[0] === 'rm' && c[2] === stateA.containerId).length, 1)
    assert.equal(h.containers.has(stateB.containerId), true, 'Concurrent run B untouched')

    await teardownE2ERun(
      { stateFilePath: procB.env.REPOMIND_E2E_STATE_FILE, expectedRunId: 'concurrent_b_02' },
      { execFileSync: h.execFileSync, processObj: procB },
    )
    assert.equal(h.containers.size, 0)
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('dynamic port conflicts retry safely while explicit occupied port fails closed; real static-proxy binds authoritatively', async () => {
  const ctxA = resolveRunContext({})
  const ctxB = resolveRunContext({})
  assert.notEqual(ctxA.runId, ctxB.runId)
  assert.notEqual(ctxA.stateFilePath, ctxB.stateFilePath)
  assert.equal(parseExplicitPort(''), null)
  assert.equal(parseDockerBoundPort('127.0.0.1:55432\n'), 55432)
  assert.throws(() => parseDockerBoundPort('0.0.0.0:55432\n'), /loopback/i)

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'p12-ports-'))
  try {
    // 1. Transient dynamic bind conflict retries Docker & proxy safely.
    let dockerStartAttempts = 0
    let proxySpawnAttempts = 0
    const retryHarness = makeMockHarness(
      {},
      {
        onDockerStart: () => {
          dockerStartAttempts += 1
          if (dockerStartAttempts === 1) {
            const err = new Error('Bind for 127.0.0.1:0 failed: port is already allocated')
            err.stderr = err.message
            throw err
          }
        },
        onSpawn: ({ args, env, child }) => {
          if (!args.some((a) => String(a).endsWith('static-proxy.mjs'))) return false
          proxySpawnAttempts += 1
          if (proxySpawnAttempts === 1) {
            child.exitCode = 98
            return true
          }
          fs.writeFileSync(
            env.E2E_PROXY_PORT_FILE,
            JSON.stringify({ port: 51234, runId: env.E2E_RUN_ID }),
            'utf-8',
          )
          return true
        },
      },
    )
    retryHarness.processObj.env = { REPOMIND_E2E_RUN_ID: 'retry_ports_01' }
    const retryState = await setupE2ERun(
      { frontendDir: tmpDir, backendDir: tmpDir, e2eDir: tmpDir, stateDir: tmpDir, skipBuild: true },
      {
        execFileSync: retryHarness.execFileSync,
        spawn: retryHarness.spawn,
        fetch: async () => ({
          status: 200,
          headers: new Headers({ 'x-repomind-e2e-run-id': 'retry_ports_01' }),
          text: async () => JSON.stringify({ status: 'ok', database: { status: 'connected' } }),
        }),
        processObj: retryHarness.processObj,
      },
    )
    assert.equal(dockerStartAttempts, 2)
    assert.equal(proxySpawnAttempts, 2)
    assert.equal(retryState.frontendPort, 51234)
    await teardownE2ERun(
      { stateFilePath: retryHarness.processObj.env.REPOMIND_E2E_STATE_FILE, expectedRunId: 'retry_ports_01' },
      { execFileSync: retryHarness.execFileSync, processObj: retryHarness.processObj },
    )

    // 2. Real static-proxy.mjs authoritative bind with port=0, and fail closed with exit code 98 when occupied.
    const distDir = path.join(tmpDir, 'dist')
    fs.mkdirSync(distDir, { recursive: true })
    fs.writeFileSync(path.join(distDir, 'index.html'), '<html>ok</html>', 'utf-8')
    const portFile = path.join(tmpDir, 'real-proxy-port.json')

    const proxyProc = realSpawn(process.execPath, [path.join(__dirname, 'static-proxy.mjs')], {
      cwd: frontendDirReal,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: {
        ...process.env,
        E2E_DIST_DIR: distDir,
        E2E_FRONTEND_PORT: '0',
        E2E_BACKEND_PORT: '59999',
        E2E_PROXY_PORT_FILE: portFile,
        E2E_RUN_ID: 'real_proxy_bind',
      },
    })
    let boundPort = 0
    try {
      for (let i = 0; i < 40; i++) {
        if (fs.existsSync(portFile)) {
          boundPort = JSON.parse(fs.readFileSync(portFile, 'utf-8')).port
          break
        }
        await new Promise((r) => setTimeout(r, 100))
      }
      assert.ok(boundPort > 0, 'static-proxy must bind OS port atomically on 127.0.0.1:0')
      const resp = await fetch(`http://127.0.0.1:${boundPort}/`)
      assert.equal(resp.status, 200)
      assert.equal(resp.headers.get('x-repomind-e2e-run-id'), 'real_proxy_bind')

      // Attempt second bind on occupied explicit port -> must fail with exit code 98 (EADDRINUSE).
      const clashExit = await new Promise((resolve) => {
        const clashProc = realSpawn(process.execPath, [path.join(__dirname, 'static-proxy.mjs')], {
          cwd: frontendDirReal,
          stdio: ['ignore', 'pipe', 'pipe'],
          env: {
            ...process.env,
            E2E_DIST_DIR: distDir,
            E2E_FRONTEND_PORT: String(boundPort),
            E2E_BACKEND_PORT: '59999',
            E2E_RUN_ID: 'clash_proxy_bind',
          },
        })
        let stderr = ''
        clashProc.stderr.on('data', (chunk) => {
          stderr += String(chunk)
        })
        clashProc.on('exit', (code) => resolve({ code, stderr }))
      })
      assert.equal(clashExit.code, 98)
      assert.match(clashExit.stderr, /EADDRINUSE/)
    } finally {
      proxyProc.kill('SIGTERM')
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

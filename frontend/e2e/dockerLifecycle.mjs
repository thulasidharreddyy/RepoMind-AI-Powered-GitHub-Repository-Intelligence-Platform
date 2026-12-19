import { execFileSync as defaultExecFileSync, spawn as defaultSpawn } from 'node:child_process'
import crypto from 'node:crypto'
import fsDefault from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const RUN_ID_RE = /^[a-zA-Z0-9_-]{6,64}$/
const CONTAINER_ID_RE = /^[0-9a-f]{12,64}$/
const STATE_PREFIX = 'repomind-p12-state-'
const RUN_LOCK_PREFIX = 'repomind-p12-run-'
const PORT_CONFLICT_RE = /port is already allocated|address already in use|eaddrinuse|wsaeaddrinuse|bind.*failed/i
const DEFAULT_BIND_RETRIES = 3

export function generateRunId() {
  return `${Date.now().toString(36)}_${crypto.randomBytes(6).toString('hex')}`
}

export function isValidRunId(runId) {
  return typeof runId === 'string' && RUN_ID_RE.test(runId)
}

export function isValidContainerId(containerId) {
  return typeof containerId === 'string' && CONTAINER_ID_RE.test(containerId)
}

export function getStateFilePath(runId, baseDir = os.tmpdir()) {
  if (!isValidRunId(runId)) {
    throw new Error(`Invalid E2E run identifier: ${String(runId)}`)
  }
  return path.join(baseDir, `${STATE_PREFIX}${runId}.json`)
}

export function getRunLockPath(runId, baseDir = os.tmpdir()) {
  if (!isValidRunId(runId)) {
    throw new Error(`Invalid E2E run identifier: ${String(runId)}`)
  }
  return path.join(baseDir, `${RUN_LOCK_PREFIX}${runId}.lock`)
}

export function resolveRunContext(env = process.env, baseDir = os.tmpdir()) {
  const existingRunId = env.REPOMIND_E2E_RUN_ID
  let runId
  if (existingRunId !== undefined && String(existingRunId).trim() !== '') {
    if (!isValidRunId(existingRunId)) {
      throw new Error(`Invalid REPOMIND_E2E_RUN_ID: ${String(existingRunId)}`)
    }
    runId = existingRunId
  } else {
    runId = generateRunId()
  }

  const rawStateFile = env.REPOMIND_E2E_STATE_FILE
  const stateFilePath =
    typeof rawStateFile === 'string' && rawStateFile.trim()
      ? path.resolve(rawStateFile.trim())
      : getStateFilePath(runId, baseDir)
  const runLockPath = getRunLockPath(runId, baseDir)
  return { runId, stateFilePath, runLockPath }
}

export function parseExplicitPort(explicitPort, label = 'port') {
  if (explicitPort === undefined || explicitPort === null || String(explicitPort).trim() === '') {
    return null
  }
  const parsed = Number(String(explicitPort).trim())
  if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
    throw new Error(`Invalid explicit port override for ${label}: ${String(explicitPort)}`)
  }
  return parsed
}

export function parseDockerBoundPort(portOutput, containerId = '') {
  const lines = String(portOutput || '')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
  for (const line of lines) {
    const match = /^127\.0\.0\.1:(\d{1,5})$/.exec(line)
    if (match) {
      const port = Number(match[1])
      if (Number.isInteger(port) && port >= 1 && port <= 65535) {
        return port
      }
    }
  }
  throw new Error(
    `Could not determine loopback PostgreSQL port from docker port output for container ${containerId || '<unknown>'}: ${JSON.stringify(String(portOutput || '').trim())}`,
  )
}

function randomPassword() {
  return crypto.randomBytes(16).toString('hex')
}

export function writeStateFile(stateFilePath, state, fsMod = fsDefault) {
  fsMod.mkdirSync(path.dirname(stateFilePath), { recursive: true })
  const tmpPath = `${stateFilePath}.${process.pid}.${crypto.randomBytes(4).toString('hex')}.tmp`
  fsMod.writeFileSync(tmpPath, JSON.stringify(state, null, 2), 'utf-8')
  fsMod.renameSync(tmpPath, stateFilePath)
}

function claimExclusiveFile(filePath, payload, conflictMessage, fsMod = fsDefault) {
  fsMod.mkdirSync(path.dirname(filePath), { recursive: true })
  try {
    fsMod.writeFileSync(filePath, JSON.stringify(payload, null, 2), {
      encoding: 'utf-8',
      flag: 'wx',
    })
  } catch (err) {
    if (err && typeof err === 'object' && err.code === 'EEXIST') {
      const wrapped = new Error(conflictMessage)
      wrapped.code = 'EEXIST'
      throw wrapped
    }
    throw err
  }
}

function releaseOwnedLockFile(filePath, ownerInstanceId, runId, fsMod = fsDefault) {
  if (!filePath || !fsMod.existsSync(filePath)) return
  let parsed = null
  try {
    parsed = JSON.parse(fsMod.readFileSync(filePath, 'utf-8'))
  } catch {
    return
  }
  if (
    parsed &&
    typeof parsed === 'object' &&
    parsed.ownerInstanceId === ownerInstanceId &&
    parsed.runId === runId
  ) {
    try {
      fsMod.unlinkSync(filePath)
    } catch (err) {
      if (!err || err.code !== 'ENOENT') throw err
    }
  }
}

export function killOwnedPid(pid, { processObj = process, execFileSync = defaultExecFileSync } = {}) {
  if (!Number.isInteger(pid) || pid <= 0) return { killed: false }
  try {
    if (processObj.platform === 'win32') {
      execFileSync('taskkill', ['/F', '/T', '/PID', String(pid)], { stdio: 'ignore' })
    } else {
      processObj.kill(pid, 'SIGTERM')
    }
    return { killed: true }
  } catch {
    return { killed: false }
  }
}

export function inspectOwnedContainer(
  containerId,
  expectedRunId,
  { execFileSync = defaultExecFileSync } = {},
) {
  if (!isValidContainerId(containerId)) {
    throw new Error(`Refusing container inspection for invalid container ID: ${String(containerId)}`)
  }
  let raw = ''
  try {
    raw = execFileSync(
      'docker',
      [
        'inspect',
        '--format',
        '{{.Id}}|{{index .Config.Labels "repomind.e2e.managed"}}|{{index .Config.Labels "repomind.e2e.run_id"}}',
        containerId,
      ],
      { encoding: 'utf-8', stdio: ['ignore', 'pipe', 'pipe'] },
    ).trim()
  } catch (err) {
    const stderr = String(err?.stderr || err?.message || '')
    if (/no such object|no such container|could not find/i.test(stderr)) {
      return { exists: false, owned: false }
    }
    throw new Error(`Failed to inspect Docker container ${containerId}: ${stderr || err.message}`)
  }

  const [inspectedId = '', managed = '', labelRunId = ''] = raw.split('|')
  const owned =
    inspectedId === containerId &&
    managed === 'true' &&
    isValidRunId(expectedRunId) &&
    labelRunId === expectedRunId

  return { exists: true, owned, inspectedId, managed, labelRunId }
}

export function removeOwnedContainer(
  containerId,
  expectedRunId,
  { execFileSync = defaultExecFileSync } = {},
) {
  const inspected = inspectOwnedContainer(containerId, expectedRunId, { execFileSync })
  if (!inspected.exists) {
    return { status: 'already_absent', removedContainerId: null }
  }
  if (!inspected.owned) {
    throw new Error(
      `Ownership verification refused removal of container ${containerId} (expected run_id=${expectedRunId}, found run_id=${inspected.labelRunId || 'none'}, managed=${inspected.managed || 'none'}).`,
    )
  }
  execFileSync('docker', ['rm', '-f', containerId], {
    encoding: 'utf-8',
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  return { status: 'removed', removedContainerId: containerId }
}

export async function waitForHttp(url, timeoutMs, predicate, fetchFn = globalThis.fetch) {
  const deadline = Date.now() + timeoutMs
  let lastDetail = 'no response'
  while (Date.now() < deadline) {
    try {
      const resp = await fetchFn(url)
      const body = await resp.text()
      if (predicate(resp, body)) {
        return
      }
      lastDetail = `status=${resp.status}`
    } catch (err) {
      lastDetail = err?.message || 'fetch error'
    }
    await new Promise((r) => setTimeout(r, 350))
  }
  throw new Error(`Timed out waiting for ${url} (${lastDetail})`)
}

export async function waitForPortFile(
  portFilePath,
  expectedRunId,
  child,
  logPath,
  timeoutMs = 60000,
  fsMod = fsDefault,
) {
  let exitInfo = null
  if (child && typeof child.once === 'function') {
    child.once('exit', (code, signal) => {
      exitInfo = { code, signal }
    })
  }
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (fsMod.existsSync(portFilePath)) {
      try {
        const parsed = JSON.parse(fsMod.readFileSync(portFilePath, 'utf-8'))
        const port = Number(parsed?.port)
        if (
          Number.isInteger(port) &&
          port >= 1 &&
          port <= 65535 &&
          (!parsed.runId || !expectedRunId || parsed.runId === expectedRunId)
        ) {
          return port
        }
      } catch {
        // Wait for atomic rename / complete write.
      }
    }

    const exited =
      exitInfo !== null || (child && typeof child.exitCode === 'number' && child.exitCode !== null)
    if (exited) {
      const code = exitInfo?.code ?? child?.exitCode
      let logTail = ''
      try {
        if (logPath && fsMod.existsSync(logPath)) {
          logTail = fsMod.readFileSync(logPath, 'utf-8').slice(-600)
        }
      } catch {
        // ignore
      }
      const err = new Error(
        `Process exited before publishing bound port file ${portFilePath} (exitCode=${String(code)})${logTail ? `: ${logTail}` : ''}`,
      )
      if (code === 98 || PORT_CONFLICT_RE.test(logTail)) {
        err.code = 'EADDRINUSE'
      }
      throw err
    }

    await new Promise((r) => setTimeout(r, 150))
  }
  throw new Error(`Timed out waiting for bound port file ${portFilePath}`)
}

async function startAuthoritativePostgresContainer({
  containerName,
  runId,
  adminPw,
  explicitPgPort,
  maxRetries,
  state,
  stateFilePath,
  execFileSync,
  fsMod,
}) {
  const attempts = explicitPgPort !== null ? 1 : maxRetries
  for (let attempt = 1; attempt <= attempts; attempt++) {
    const requestedPort = explicitPgPort ?? 0
    const createdIdRaw = execFileSync(
      'docker',
      [
        'create',
        '--name',
        containerName,
        '--label',
        'repomind.e2e.managed=true',
        '--label',
        `repomind.e2e.run_id=${runId}`,
        '--tmpfs',
        '/var/lib/postgresql/data:rw,nosuid,size=512m',
        '-e',
        'POSTGRES_USER=pgadmin',
        '-e',
        `POSTGRES_PASSWORD=${adminPw}`,
        '-e',
        'POSTGRES_DB=postgres',
        '-p',
        `127.0.0.1:${requestedPort}:5432`,
        'postgres:16-alpine',
      ],
      { encoding: 'utf-8', stdio: ['ignore', 'pipe', 'pipe'] },
    )
    const createdId = String(createdIdRaw || '').trim()
    if (!isValidContainerId(createdId)) {
      throw new Error(`Unexpected container ID returned by docker create: ${createdId}`)
    }
    state.containerId = createdId
    writeStateFile(stateFilePath, state, fsMod)

    try {
      execFileSync('docker', ['start', createdId], {
        encoding: 'utf-8',
        stdio: ['ignore', 'pipe', 'pipe'],
      })
      const portOut = execFileSync('docker', ['port', createdId, '5432/tcp'], {
        encoding: 'utf-8',
        stdio: ['ignore', 'pipe', 'pipe'],
      })
      const boundPort = parseDockerBoundPort(portOut, createdId)
      state.pgPort = boundPort
      writeStateFile(stateFilePath, state, fsMod)
      return { createdId, pgPort: boundPort }
    } catch (err) {
      const detail = String(err?.stderr || err?.message || err)
      const isPortConflict = PORT_CONFLICT_RE.test(detail)
      if (isPortConflict && explicitPgPort !== null) {
        throw new Error(
          `Explicit E2E PostgreSQL port ${explicitPgPort} is already occupied or unavailable: ${detail}`,
        )
      }
      if (!isPortConflict || attempt >= attempts) {
        throw err
      }
      removeOwnedContainer(createdId, runId, { execFileSync })
      state.containerId = null
      writeStateFile(stateFilePath, state, fsMod)
    }
  }
  throw new Error('Exhausted PostgreSQL dynamic port bind retries.')
}

async function spawnWithAuthoritativePort({
  serviceLabel,
  explicitPort,
  maxRetries,
  portFilePath,
  logPath,
  runId,
  spawnFn,
  processObj,
  execFileSync,
  fsMod,
  waitPortFn,
  timeoutMs,
  onPidChange,
}) {
  const attempts = explicitPort !== null ? 1 : maxRetries
  for (let attempt = 1; attempt <= attempts; attempt++) {
    try {
      if (fsMod.existsSync(portFilePath)) fsMod.unlinkSync(portFilePath)
    } catch {
      // ignore pre-cleanup errors
    }

    const logFd = fsMod.openSync(logPath, 'w')
    const child = spawnFn(explicitPort ?? 0, logFd)
    fsMod.closeSync(logFd)
    onPidChange(child?.pid ?? null)

    try {
      const port = await waitPortFn(portFilePath, runId, child, logPath, timeoutMs, fsMod)
      return { child, port }
    } catch (err) {
      if (child?.pid) killOwnedPid(child.pid, { processObj, execFileSync })
      onPidChange(null)
      const isConflict = err?.code === 'EADDRINUSE' || PORT_CONFLICT_RE.test(String(err?.message || ''))
      if (isConflict && explicitPort !== null) {
        throw new Error(
          `Explicit E2E ${serviceLabel} port ${explicitPort} is already occupied (EADDRINUSE): ${err.message}`,
        )
      }
      if (!isConflict || attempt >= attempts) {
        throw err
      }
    }
  }
  throw new Error(`Exhausted ${serviceLabel} dynamic port bind retries.`)
}

export async function setupE2ERun(options = {}, deps = {}) {
  const execFileSync = deps.execFileSync || defaultExecFileSync
  const spawn = deps.spawn || defaultSpawn
  const fsMod = deps.fs || fsDefault
  const fetchFn = deps.fetch || globalThis.fetch
  const processObj = deps.processObj || process
  const waitPortFn = deps.waitForPortFile || waitForPortFile
  const maxBindRetries = Number.isInteger(options.maxBindRetries)
    ? Math.max(1, options.maxBindRetries)
    : DEFAULT_BIND_RETRIES

  const frontendDir = options.frontendDir
  const backendDir = options.backendDir
  const e2eDir = options.e2eDir
  const stateDir = options.stateDir || os.tmpdir()

  const { runId, stateFilePath, runLockPath } = resolveRunContext(processObj.env, stateDir)
  const explicitPgPort = parseExplicitPort(processObj.env.E2E_PG_PORT, 'E2E_PG_PORT')
  const explicitBackendPort = parseExplicitPort(processObj.env.E2E_BACKEND_PORT, 'E2E_BACKEND_PORT')
  const explicitFrontendPort = parseExplicitPort(
    processObj.env.E2E_FRONTEND_PORT,
    'E2E_FRONTEND_PORT',
  )

  const ownerInstanceId = crypto.randomUUID()
  const containerName = `repomind_pg16_p12_${runId}`

  // Claim runId lock exclusively BEFORE inspecting/mutating state or spawning anything.
  claimExclusiveFile(
    runLockPath,
    {
      runId,
      ownerInstanceId,
      pid: process.pid,
      stateFilePath,
      createdAt: new Date().toISOString(),
    },
    `Refusing E2E setup: run ID "${runId}" is already active or locked at ${runLockPath}.`,
    fsMod,
  )

  let claimedRunLock = true
  let claimedStateFile = false
  let tempRoot = null
  let backendChild = null
  let proxyChild = null

  const state = {
    stateVersion: 2,
    runId,
    ownerInstanceId,
    containerName,
    containerId: null,
    pgPort: explicitPgPort,
    backendPort: explicitBackendPort,
    frontendPort: explicitFrontendPort,
    frontendUrl: null,
    tempRoot: null,
    runLockPath,
    backendPid: null,
    proxyPid: null,
  }

  try {
    claimExclusiveFile(
      stateFilePath,
      state,
      `Refusing E2E setup: state file "${stateFilePath}" already exists.`,
      fsMod,
    )
    claimedStateFile = true

    const distIndex = path.join(frontendDir, 'dist', 'index.html')
    if (!options.skipBuild && !fsMod.existsSync(distIndex)) {
      execFileSync(processObj.platform === 'win32' ? 'npm.cmd' : 'npm', ['run', 'build'], {
        cwd: frontendDir,
        stdio: 'inherit',
        shell: processObj.platform === 'win32',
      })
    }

    const adminPw = randomPassword()
    const testPw = randomPassword()
    tempRoot = fsMod.mkdtempSync(path.join(stateDir, `repomind-p12-${runId}-`))
    const chromaDir = path.join(tempRoot, 'chroma')
    fsMod.mkdirSync(chromaDir, { recursive: true })
    state.tempRoot = tempRoot
    writeStateFile(stateFilePath, state, fsMod)

    const { createdId, pgPort } = await startAuthoritativePostgresContainer({
      containerName,
      runId,
      adminPw,
      explicitPgPort,
      maxRetries: maxBindRetries,
      state,
      stateFilePath,
      execFileSync,
      fsMod,
    })

    let pgReady = false
    for (let i = 0; i < 60; i++) {
      try {
        execFileSync(
          'docker',
          ['exec', createdId, 'psql', '-h', '127.0.0.1', '-U', 'pgadmin', '-d', 'postgres', '-c', 'SELECT 1;'],
          { stdio: 'ignore' },
        )
        pgReady = true
        break
      } catch {
        await new Promise((r) => setTimeout(r, 350))
      }
    }
    if (!pgReady) {
      throw new Error(`Ephemeral PG 16 container ${createdId} did not become ready in time.`)
    }

    execFileSync(
      'docker',
      [
        'exec',
        createdId,
        'psql',
        '-h',
        '127.0.0.1',
        '-U',
        'pgadmin',
        '-d',
        'postgres',
        '-c',
        `CREATE ROLE repomind_test_role WITH LOGIN PASSWORD '${testPw}';`,
      ],
      { stdio: 'pipe' },
    )
    execFileSync(
      'docker',
      [
        'exec',
        createdId,
        'psql',
        '-h',
        '127.0.0.1',
        '-U',
        'pgadmin',
        '-d',
        'postgres',
        '-c',
        'CREATE DATABASE repomind_test OWNER repomind_test_role;',
      ],
      { stdio: 'pipe' },
    )

    const testAsyncUrl = `postgresql+asyncpg://repomind_test_role:${testPw}@127.0.0.1:${pgPort}/repomind_test`
    const testSyncUrl = `postgresql+psycopg2://repomind_test_role:${testPw}@127.0.0.1:${pgPort}/repomind_test`

    const proxyPortFile = path.join(tempRoot, 'e2e-proxy-port.json')
    const backendPortFile = path.join(tempRoot, 'e2e-backend-port.json')
    const proxyLogPath = path.join(tempRoot, 'e2e-proxy.log')
    const backendLogPath = path.join(tempRoot, 'e2e-backend.log')

    const proxyResult = await spawnWithAuthoritativePort({
      serviceLabel: 'frontend proxy',
      explicitPort: explicitFrontendPort,
      maxRetries: maxBindRetries,
      portFilePath: proxyPortFile,
      logPath: proxyLogPath,
      runId,
      processObj,
      execFileSync,
      fsMod,
      waitPortFn,
      timeoutMs: 15000,
      spawnFn: (requestedPort, logFd) =>
        spawn(processObj.execPath, [path.join(e2eDir, 'static-proxy.mjs')], {
          cwd: frontendDir,
          stdio: ['ignore', logFd, logFd],
          env: {
            ...processObj.env,
            E2E_DIST_DIR: path.join(frontendDir, 'dist'),
            E2E_FRONTEND_PORT: String(requestedPort),
            E2E_PROXY_PORT_FILE: proxyPortFile,
            E2E_BACKEND_PORT_FILE: backendPortFile,
            E2E_RUN_ID: runId,
          },
        }),
      onPidChange: (pid) => {
        state.proxyPid = pid
        writeStateFile(stateFilePath, state, fsMod)
      },
    })
    proxyChild = proxyResult.child
    const frontendPort = proxyResult.port
    const frontendUrl = `http://127.0.0.1:${frontendPort}`
    state.frontendPort = frontendPort
    state.frontendUrl = frontendUrl
    writeStateFile(stateFilePath, state, fsMod)

    const pythonExe = fsMod.existsSync(path.join(backendDir, 'venv', 'Scripts', 'python.exe'))
      ? path.join(backendDir, 'venv', 'Scripts', 'python.exe')
      : path.join(backendDir, 'venv', 'bin', 'python')

    const backendResult = await spawnWithAuthoritativePort({
      serviceLabel: 'backend server',
      explicitPort: explicitBackendPort,
      maxRetries: maxBindRetries,
      portFilePath: backendPortFile,
      logPath: backendLogPath,
      runId,
      processObj,
      execFileSync,
      fsMod,
      waitPortFn,
      timeoutMs: 60000,
      spawnFn: (requestedPort, logFd) =>
        spawn(pythonExe, [path.join(backendDir, 'scripts', 'phase12_e2e_server.py')], {
          cwd: backendDir,
          stdio: ['ignore', logFd, logFd],
          env: {
            ...processObj.env,
            ENVIRONMENT: 'testing',
            TEST_DATABASE_URL: testAsyncUrl,
            ALEMBIC_DATABASE_URL: testSyncUrl,
            E2E_CHROMA_DIR: chromaDir,
            E2E_BACKEND_PORT: String(requestedPort),
            E2E_BACKEND_PORT_FILE: backendPortFile,
            E2E_ORIGIN: frontendUrl,
            E2E_RUN_ID: runId,
          },
        }),
      onPidChange: (pid) => {
        state.backendPid = pid
        writeStateFile(stateFilePath, state, fsMod)
      },
    })
    backendChild = backendResult.child
    const backendPort = backendResult.port
    state.backendPort = backendPort
    writeStateFile(stateFilePath, state, fsMod)

    await waitForHttp(
      `http://127.0.0.1:${backendPort}/api/v1/health`,
      60000,
      (resp, body) => {
        if (resp.status !== 200) return false
        if (resp.headers.get('x-repomind-e2e-run-id') !== runId) return false
        try {
          const parsed = JSON.parse(body)
          return parsed.status === 'ok' && parsed.database?.status === 'connected'
        } catch {
          return false
        }
      },
      fetchFn,
    )

    await waitForHttp(
      `${frontendUrl}/api/v1/health`,
      15000,
      (resp) => resp.status === 200 && resp.headers.get('x-repomind-e2e-run-id') === runId,
      fetchFn,
    )

    processObj.env.REPOMIND_E2E_RUN_ID = runId
    processObj.env.REPOMIND_E2E_STATE_FILE = stateFilePath
    processObj.env.E2E_BASE_URL = frontendUrl

    return state
  } catch (setupErr) {
    const rollbackErrors = []
    if (proxyChild?.pid) killOwnedPid(proxyChild.pid, { processObj, execFileSync })
    if (backendChild?.pid) killOwnedPid(backendChild.pid, { processObj, execFileSync })

    let containerClean = true
    if (state.containerId && isValidContainerId(state.containerId)) {
      containerClean = false
      try {
        removeOwnedContainer(state.containerId, runId, { execFileSync })
        containerClean = true
      } catch (rmErr) {
        rollbackErrors.push(rmErr.message)
      }
    }

    if (containerClean) {
      if (claimedStateFile) {
        try {
          releaseOwnedLockFile(stateFilePath, ownerInstanceId, runId, fsMod)
        } catch (unlinkErr) {
          rollbackErrors.push(unlinkErr.message)
        }
      }
      if (claimedRunLock) {
        try {
          releaseOwnedLockFile(runLockPath, ownerInstanceId, runId, fsMod)
        } catch (unlinkErr) {
          rollbackErrors.push(unlinkErr.message)
        }
      }
    }

    let backendTail = ''
    try {
      const logFile = tempRoot ? path.join(tempRoot, 'e2e-backend.log') : ''
      if (logFile && fsMod.existsSync(logFile)) {
        backendTail = fsMod.readFileSync(logFile, 'utf-8').slice(-800)
      }
    } catch {
      // ignore log read failure
    }

    if (tempRoot && rollbackErrors.length === 0 && !backendTail && containerClean) {
      try {
        fsMod.rmSync(tempRoot, { recursive: true, force: true })
      } catch {
        // ignore temp cleanup failure during rollback
      }
    }

    const extra = [
      rollbackErrors.length ? `Rollback errors: ${rollbackErrors.join('; ')}` : '',
      backendTail ? `Diagnostics preserved in ${tempRoot} (tail: ${backendTail})` : '',
    ]
      .filter(Boolean)
      .join(' | ')
    throw new Error(extra ? `${setupErr.message} (${extra})` : setupErr.message)
  }
}

export async function teardownE2ERun(options = {}, deps = {}) {
  const execFileSync = deps.execFileSync || defaultExecFileSync
  const fsMod = deps.fs || fsDefault
  const processObj = deps.processObj || process

  const rawStateFilePath =
    options.stateFilePath || processObj.env.REPOMIND_E2E_STATE_FILE || ''
  const stateFilePath = rawStateFilePath ? path.resolve(rawStateFilePath) : ''
  const expectedRunId = options.expectedRunId || processObj.env.REPOMIND_E2E_RUN_ID || ''

  if (!stateFilePath || !fsMod.existsSync(stateFilePath)) {
    return { status: 'no_state', removedContainerId: null, warnings: [] }
  }

  const teardownLockPath = `${stateFilePath}.teardown.lock`
  const teardownToken = crypto.randomUUID()
  const lockWaitMs = Number.isInteger(options.teardownLockWaitMs)
    ? options.teardownLockWaitMs
    : 5000
  const lockDeadline = Date.now() + lockWaitMs
  let lockAcquired = false

  while (!lockAcquired) {
    try {
      claimExclusiveFile(
        teardownLockPath,
        { teardownToken, pid: process.pid, createdAt: new Date().toISOString() },
        'Teardown already in progress.',
        fsMod,
      )
      lockAcquired = true
    } catch (lockErr) {
      if (lockErr?.code !== 'EEXIST') throw lockErr
      if (!fsMod.existsSync(stateFilePath)) {
        return { status: 'no_state', removedContainerId: null, warnings: [] }
      }
      if (Date.now() >= lockDeadline) {
        return {
          status: 'teardown_in_progress',
          removedContainerId: null,
          warnings: [`Concurrent teardown lock active at ${teardownLockPath}.`],
        }
      }
      await new Promise((r) => setTimeout(r, 25))
    }
  }

  try {
    if (!fsMod.existsSync(stateFilePath)) {
      return { status: 'no_state', removedContainerId: null, warnings: [] }
    }

    let state = null
    try {
      state = JSON.parse(fsMod.readFileSync(stateFilePath, 'utf-8'))
    } catch (parseErr) {
      return {
        status: 'invalid_state',
        removedContainerId: null,
        warnings: [`Malformed state file ${stateFilePath}: ${parseErr.message}`],
      }
    }

    if (
      !state ||
      typeof state !== 'object' ||
      !isValidRunId(state.runId) ||
      (expectedRunId && state.runId !== expectedRunId)
    ) {
      return {
        status: 'invalid_state',
        removedContainerId: null,
        warnings: [
          `State file ${stateFilePath} does not match expected run_id=${expectedRunId || '<unset>'}.`,
        ],
      }
    }

    const warnings = []
    killOwnedPid(state.proxyPid, { processObj, execFileSync })
    killOwnedPid(state.backendPid, { processObj, execFileSync })

    let removedContainerId = null
    let containerClean = false

    if (state.containerId) {
      if (!isValidContainerId(state.containerId)) {
        warnings.push(`Invalid containerId in state file ${stateFilePath}; skipped docker removal.`)
      } else {
        try {
          const res = removeOwnedContainer(state.containerId, state.runId, { execFileSync })
          removedContainerId = res.removedContainerId
          containerClean = true
        } catch (rmErr) {
          warnings.push(rmErr.message)
        }
      }
    } else {
      containerClean = true
    }

    if (containerClean) {
      try {
        if (fsMod.existsSync(stateFilePath)) {
          fsMod.unlinkSync(stateFilePath)
        }
      } catch (unlinkErr) {
        if (!unlinkErr || unlinkErr.code !== 'ENOENT') {
          warnings.push(`Could not remove state file ${stateFilePath}: ${unlinkErr.message}`)
        }
      }

      if (state.runLockPath) {
        try {
          releaseOwnedLockFile(state.runLockPath, state.ownerInstanceId, state.runId, fsMod)
        } catch (lockErr) {
          warnings.push(`Could not remove run lock ${state.runLockPath}: ${lockErr.message}`)
        }
      }

      if (state.tempRoot && !processObj.env.REPOMIND_E2E_KEEP_LOGS) {
        for (let i = 0; i < 5; i++) {
          try {
            fsMod.rmSync(state.tempRoot, { recursive: true, force: true })
            break
          } catch {
            await new Promise((r) => setTimeout(r, 200))
          }
        }
      }
    } else if (state.tempRoot) {
      warnings.push(`Preserved diagnostic logs in ${state.tempRoot} because container cleanup failed.`)
    }

    if (warnings.length > 0 && !options.returnWarnings) {
      throw new Error(`E2E teardown reported errors: ${warnings.join(' | ')}`)
    }

    return {
      status: warnings.length ? 'partial_error' : 'cleaned',
      removedContainerId,
      warnings,
    }
  } finally {
    try {
      if (fsMod.existsSync(teardownLockPath)) {
        const lockContent = JSON.parse(fsMod.readFileSync(teardownLockPath, 'utf-8'))
        if (lockContent?.teardownToken === teardownToken) {
          fsMod.unlinkSync(teardownLockPath)
        }
      }
    } catch {
      // ignore teardown lock cleanup failure
    }
  }
}

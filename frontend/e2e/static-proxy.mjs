import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'

const distDir = path.resolve(process.env.E2E_DIST_DIR || 'dist')
const listenPort = Number(process.env.E2E_FRONTEND_PORT ?? '0')
const explicitBackendPort = Number(process.env.E2E_BACKEND_PORT || '0')
const backendPortFile = (process.env.E2E_BACKEND_PORT_FILE || '').trim()
const runId = process.env.E2E_RUN_ID || ''
const portFile = (process.env.E2E_PROXY_PORT_FILE || '').trim()

if (
  !Number.isInteger(listenPort) ||
  listenPort < 0 ||
  listenPort > 65535 ||
  (Number.isInteger(explicitBackendPort) ? explicitBackendPort < 0 || explicitBackendPort > 65535 : true) ||
  (explicitBackendPort <= 0 && !backendPortFile)
) {
  console.error(
    'E2E_FRONTEND_PORT (0..65535) and either E2E_BACKEND_PORT (1..65535) or E2E_BACKEND_PORT_FILE are required.',
  )
  process.exit(1)
}

let cachedBackendPort = explicitBackendPort > 0 ? explicitBackendPort : 0

function resolveBackendPort() {
  if (cachedBackendPort > 0) return cachedBackendPort
  if (!backendPortFile || !fs.existsSync(backendPortFile)) return 0
  try {
    const parsed = JSON.parse(fs.readFileSync(backendPortFile, 'utf8'))
    const candidate = Number(parsed?.port || 0)
    if (Number.isInteger(candidate) && candidate > 0 && candidate <= 65535) {
      cachedBackendPort = candidate
      return cachedBackendPort
    }
  } catch {
    return 0
  }
  return 0
}

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.woff2': 'font/woff2',
  '.txt': 'text/plain; charset=utf-8',
}

function serveStatic(reqPath, res) {
  const cleanPath = decodeURIComponent((reqPath || '/').split('?')[0])
  const rel = cleanPath === '/' ? 'index.html' : cleanPath.replace(/^\/+/, '')
  let candidate = path.resolve(distDir, rel)
  if (!candidate.startsWith(distDir)) {
    res.writeHead(403)
    res.end('Forbidden')
    return
  }
  if (!fs.existsSync(candidate) || fs.statSync(candidate).isDirectory()) {
    candidate = path.join(distDir, 'index.html')
  }
  const ext = path.extname(candidate).toLowerCase()
  const headers = { 'Content-Type': MIME_TYPES[ext] || 'application/octet-stream' }
  if (runId) headers['X-RepoMind-E2E-Run-Id'] = runId
  res.writeHead(200, headers)
  fs.createReadStream(candidate).pipe(res)
}

const server = http.createServer((req, res) => {
  if ((req.url || '').startsWith('/api')) {
    const backendPort = resolveBackendPort()
    if (!backendPort) {
      res.writeHead(502, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ detail: 'E2E proxy upstream unavailable' }))
      return
    }
    const proxyReq = http.request(
      {
        hostname: '127.0.0.1',
        port: backendPort,
        path: req.url,
        method: req.method,
        headers: { ...req.headers, host: `127.0.0.1:${backendPort}` },
      },
      (proxyRes) => {
        res.writeHead(proxyRes.statusCode || 502, proxyRes.headers)
        proxyRes.pipe(res)
      },
    )
    proxyReq.on('error', () => {
      if (!res.headersSent) res.writeHead(502, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ detail: 'E2E proxy upstream unavailable' }))
    })
    req.pipe(proxyReq)
    return
  }
  serveStatic(req.url, res)
})

server.on('error', (err) => {
  const code = err && typeof err === 'object' && 'code' in err ? String(err.code) : 'ERROR'
  const message = err && typeof err === 'object' && 'message' in err ? String(err.message) : String(err)
  console.error(`E2E static/API proxy bind failure (${code}) on 127.0.0.1:${listenPort}: ${message}`)
  process.exit(code === 'EADDRINUSE' ? 98 : 1)
})

server.listen(listenPort, '127.0.0.1', () => {
  const addr = server.address()
  const boundPort = typeof addr === 'object' && addr ? addr.port : listenPort
  if (portFile) {
    fs.mkdirSync(path.dirname(portFile), { recursive: true })
    const tmpPath = `${portFile}.${process.pid}.tmp`
    fs.writeFileSync(tmpPath, JSON.stringify({ port: boundPort, runId }), { encoding: 'utf8' })
    fs.renameSync(tmpPath, portFile)
  }
  console.log(
    `E2E static/API proxy [${runId || 'anon'}] listening on http://127.0.0.1:${boundPort} -> 127.0.0.1:${cachedBackendPort || 'dynamic'}`,
  )
})

for (const sig of ['SIGINT', 'SIGTERM']) {
  process.on(sig, () => {
    server.close(() => process.exit(0))
  })
}

import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { setupE2ERun } from './dockerLifecycle.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(__dirname, '..')
const repoRoot = path.resolve(frontendDir, '..')
const backendDir = path.join(repoRoot, 'backend')

export default async function globalSetup() {
  await setupE2ERun({
    frontendDir,
    backendDir,
    e2eDir: __dirname,
  })
}

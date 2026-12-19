import { teardownE2ERun } from './dockerLifecycle.mjs'

export default async function globalTeardown() {
  await teardownE2ERun()
}

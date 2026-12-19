import fs from 'node:fs'
import { expect, test } from '@playwright/test'

function getRunBaseUrl(): string {
  const stateFile = process.env.REPOMIND_E2E_STATE_FILE
  if (stateFile && fs.existsSync(stateFile)) {
    const state = JSON.parse(fs.readFileSync(stateFile, 'utf-8')) as { frontendUrl?: string }
    if (state.frontendUrl) return state.frontendUrl
  }
  if (process.env.E2E_BASE_URL) return process.env.E2E_BASE_URL
  throw new Error('Per-run E2E baseURL could not be resolved from REPOMIND_E2E_STATE_FILE or E2E_BASE_URL.')
}

test.describe('RepoMind Phase 12 Real-Stack End-to-End QA', () => {
  test('executes full user lifecycle across registration, ingestion, code exploration, RAG chat, visualization, agents, comparison, and auth persistence', async ({
    page,
  }) => {
    const baseUrl = getRunBaseUrl()
    const urlFor = (route: string) => new URL(route, baseUrl).toString()
    const email = `e2e.qa.${Date.now()}@example.com`
    const password = 'RepoMindE2E#Password2026'

    // Step 1: Landing & Registration -> Dashboard
    await page.goto(urlFor('/'))
    await expect(page.getByRole('status')).toContainText('API · ok')
    await page.getByRole('link', { name: /Create account/i }).click()
    await expect(page).toHaveURL(/\/register$/)

    await page.locator('#auth-full-name').fill('Phase Twelve QA')
    await page.locator('#auth-email').fill(email)
    await page.locator('#auth-password').fill(password)
    await page.locator('form button[type="submit"]').click()
    await expect(page).toHaveURL(/\/dashboard$/)

    // Step 2: Connect Repository 1 (e2e-org/py-service)
    await page.getByRole('link', { name: /Connect (your first )?repository/i }).first().click()
    await expect(page).toHaveURL(/\/repositories\/new$/)

    await page.locator('#connect-url').fill('https://github.com/e2e-org/py-service')
    await page.getByRole('button', { name: 'Connect repository' }).click()
    await expect(page).toHaveURL(/\/repositories\/[0-9a-f-]+$/)
    const repo1Url = page.url()

    // Step 3: Wait for ingestion readiness, trigger code analysis + embedding sync
    await expect(page.getByText('Ingestion · ready')).toBeVisible()
    await page.getByRole('button', { name: 'Analyze code' }).click()
    await expect(page.getByRole('status')).toContainText('Analysis complete.')

    await page.getByRole('button', { name: 'Sync embeddings' }).click()
    await expect(page.getByRole('status')).toContainText('Embedding synchronization complete.')
    await expect(page.getByText(/Embeddings · ready · \d+ units/)).toBeVisible()

    // Step 4: Code Explorer tree browsing & symbol inspection
    await page.getByRole('link', { name: 'Code exploration' }).click()
    await expect(page).toHaveURL(/\/repositories\/[0-9a-f-]+\/code$/)

    await page.locator('button[title="app"]').click()
    await page.locator('button[title="app/auth.py"]').click()
    await expect(page.locator('.code-preview')).toContainText('verify_token')

    // Step 5: Grounded SSE RAG Chat & validated citation navigation back to Code Explorer
    await page.getByRole('link', { name: /Repository overview/i }).click()
    await expect(page).toHaveURL(repo1Url)
    await page.getByRole('link', { name: 'Codebase chat' }).click()
    await expect(page).toHaveURL(/\/repositories\/[0-9a-f-]+\/chat$/)

    await expect(page.getByLabel('Target Repository:')).not.toHaveValue('')
    await page.getByLabel('Message').fill('How does verify_token validate bearer tokens?')
    await page.locator('form:has([aria-label="Message"]) button[type="submit"]').click()

    await expect(page.getByText(/Token validation verifies format/)).toBeVisible()
    const citationsSection = page.getByTestId('validated-citations-section')
    await expect(citationsSection).toBeVisible()
    await citationsSection.locator('button').first().click()
    await page.locator('button.open-source').first().click()

    await expect(page).toHaveURL(/\/repositories\/[0-9a-f-]+\/code$/)
    await expect(page.locator('.code-preview')).toContainText('verify_token')
    await expect(page.locator('.line-selected').first()).toBeVisible()

    // Step 6: Architecture Visualization (Mermaid) & Interactive Dependency Explorer (React Flow)
    await page.goto(repo1Url)
    await page.getByRole('link', { name: 'Architecture visualization' }).click()
    await expect(page).toHaveURL(/\/repositories\/[0-9a-f-]+\/visualization$/)
    await expect(page.getByTestId('mermaid-diagram-section')).toBeVisible()
    await expect(page.locator('[data-testid="mermaid-svg-container"] svg')).toBeVisible()

    await page
      .getByRole('navigation', { name: 'Repository visualization' })
      .getByRole('link', { name: 'Dependencies' })
      .click()
    await expect(page).toHaveURL(/\/repositories\/[0-9a-f-]+\/dependencies$/)
    await expect(page.getByTestId('react-flow-canvas')).toBeVisible()
    await expect(page.getByTestId('node-details-panel')).toBeVisible()

    // Step 7: AI Agent Workflow (Architecture route + validated citations)
    await page.goto(repo1Url)
    await page.getByRole('link', { name: 'Agent workflows' }).click()
    await expect(page).toHaveURL(/\/repositories\/[0-9a-f-]+\/agents$/)

    await expect(page.getByLabel('Target Repository')).not.toHaveValue('')
    await page
      .getByLabel('Agent analysis request')
      .fill('Review architecture imports between routes and auth helpers')
    await page.getByRole('button', { name: 'Run Agent' }).click()

    await expect(page.getByText('Execution · completed')).toBeVisible()
    await expect(page.getByText(/Execution Trace/)).toBeVisible()
    await expect(page.getByText(/Routing and token verification collaborate/).first()).toBeVisible()
    await expect(page.getByText(/Validated Agent Citations/)).toBeVisible()

    // Step 8: Connect Repository 2 (e2e-org/ts-web) & sync embeddings
    await page.getByRole('link', { name: 'Workspace' }).first().click()
    await expect(page).toHaveURL(/\/dashboard$/)
    await page.getByRole('link', { name: /Connect repository/i }).first().click()
    await expect(page).toHaveURL(/\/repositories\/new$/)

    await page.locator('#connect-url').fill('https://github.com/e2e-org/ts-web')
    await page.getByRole('button', { name: 'Connect repository' }).click()
    await expect(page).toHaveURL(/\/repositories\/[0-9a-f-]+$/)
    await expect(page.getByText('Ingestion · ready')).toBeVisible()

    await page.getByRole('button', { name: 'Sync embeddings' }).click()
    await expect(page.getByRole('status')).toContainText('Embedding synchronization complete.')

    // Step 9: Persisted History + Multi-Repository Comparison (A/B grounded citations)
    await page.getByRole('link', { name: 'History' }).first().click()
    await expect(page).toHaveURL(/\/history$/)
    const historyRepoOption = page.locator('#rag-repo-select option', {
      hasText: 'e2e-org/py-service',
    })
    await expect(historyRepoOption).toHaveCount(1)
    const historyRepoValue = await historyRepoOption.getAttribute('value')
    await page.getByLabel('Target Repository:').selectOption(historyRepoValue!)
    await expect(page.getByText('How does verify_token validate bearer tokens?').first()).toBeVisible()

    await page.getByRole('link', { name: 'Compare' }).first().click()
    await expect(page).toHaveURL(/\/compare$/)

    const repoAOption = page.locator('#compare-repo-a option', { hasText: 'e2e-org/py-service' })
    const repoBOption = page.locator('#compare-repo-b option', { hasText: 'e2e-org/ts-web' })
    await expect(repoAOption).toHaveCount(1)
    await expect(repoBOption).toHaveCount(1)
    const repoAOptionValue = await repoAOption.getAttribute('value')
    const repoBOptionValue = await repoBOption.getAttribute('value')
    expect(repoAOptionValue).toBeTruthy()
    expect(repoBOptionValue).toBeTruthy()

    await page.locator('#compare-repo-b').selectOption('')
    await page.locator('#compare-repo-a').selectOption(repoAOptionValue!)
    await page.locator('#compare-repo-b').selectOption(repoBOptionValue!)
    await page
      .getByLabel('Comparison focus query')
      .fill('Compare authentication token helpers across services')
    await page.getByRole('button', { name: 'Compare Repositories' }).click()

    await expect(page.getByText('Grounded (Both Repos Cited)')).toBeVisible()
    await expect(page.getByText(/Verified Repo A Citations/)).toBeVisible()
    await expect(page.getByText(/Verified Repo B Citations/)).toBeVisible()

    // Step 10: Settings, Theme toggle, Sign Out, auth guard & re-login persistence check
    await page.getByRole('link', { name: 'Settings' }).first().click()
    await expect(page).toHaveURL(/\/settings$/)
    await expect(page.locator('.preferences')).toContainText(email)

    await page.locator('.preferences').getByLabel(/Theme/).selectOption('light')
    await expect(page.locator('html')).not.toHaveClass(/dark/)

    await page.locator('.preferences').getByRole('button', { name: 'Sign Out' }).click()
    await expect(page).toHaveURL(/\/login$/)

    await page.goto(urlFor('/dashboard'))
    await expect(page).toHaveURL(/\/login$/)

    await page.locator('#auth-email').fill(email)
    await page.locator('#auth-password').fill(password)
    await page.locator('form button[type="submit"]').click()
    await expect(page).toHaveURL(/\/dashboard$/)

    await expect(page.locator('.repository-list').getByText('py-service')).toBeVisible()
    await expect(page.locator('.repository-list').getByText('ts-web')).toBeVisible()
  })
})

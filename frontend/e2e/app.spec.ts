import { expect, test } from '@playwright/test'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const FIXTURE = path.join(HERE, 'fixtures', 'invoice.png')

// One linear scenario: the store is per-server-process, so ordering matters —
// the duplicate check is ON for the second upload by design.
test('upload → auto-accept → audit trail → duplicate → review', async ({ page }) => {
  // empty state
  await page.goto('/')
  await expect(page.getByText('Nothing processed yet')).toBeVisible()

  // upload an invoice in agentic mode (sidebar nav)
  const nav = page.getByRole('navigation', { name: 'Primary' })
  await nav.getByRole('link', { name: 'Upload' }).click()
  await expect(page.getByRole('heading', { name: 'Upload invoices' })).toBeVisible()
  await page.locator('input[type=file]').setInputFiles(FIXTURE)

  // navigates to the detail page; processing finishes and the badge lands
  await expect(page.getByText('AUTO-ACCEPT', { exact: true })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('Northwind Consulting')).toBeVisible()

  // money is rendered exactly as the Decimal string from the wire
  await expect(page.getByText('1140.00')).toBeVisible()
  await expect(page.getByText('1231.20')).toBeVisible()

  // audit trail: initial extraction, clean validation
  await expect(page.getByText('Initial extraction')).toBeVisible()
  await expect(page.getByText('validation clean')).toBeVisible()

  // SPA fallback: a hard refresh on the deep link must not 404
  await page.reload()
  await expect(page.getByText('AUTO-ACCEPT', { exact: true })).toBeVisible({ timeout: 15_000 })

  // upload the SAME invoice again -> V7 duplicate -> REVIEW with a reason
  await nav.getByRole('link', { name: 'Upload' }).click()
  await page.locator('input[type=file]').setInputFiles(FIXTURE)
  await expect(page.getByText('REVIEW', { exact: true })).toBeVisible({ timeout: 15_000 })
  // reason banner + final-violation card + attempt-trace card all carry it
  await expect(page.getByText(/V7_DUPLICATE/).first()).toBeVisible()

  // list shows both, newest first, with their decisions
  await nav.getByRole('link', { name: 'Invoices' }).click()
  const rows = page.locator('.invoice-table tbody tr')
  await expect(rows).toHaveCount(2)
  await expect(rows.first().getByText('REVIEW', { exact: true })).toBeVisible()
  await expect(rows.last().getByText('AUTO-ACCEPT', { exact: true })).toBeVisible()

  // stat cards reflect the session: 1 accepted, 1 review
  await expect(page.locator('.stat-card.green .stat-value')).toHaveText('1')
  await expect(page.locator('.stat-card.amber .stat-value')).toHaveText('1')
})

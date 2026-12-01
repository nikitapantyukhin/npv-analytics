import { expect, test } from '@playwright/test'

const portfolioId = process.env.NPV_READY_PORTFOLIO_ID

test('демо третьего спринта показывает многофакторный и исторический мост', async ({page}) => {
  test.skip(!portfolioId, 'Задайте NPV_READY_PORTFOLIO_ID после prepare_sprint3_demo.py')
  test.setTimeout(90_000)

  await page.goto(`/analysis?portfolio=${portfolioId}`)
  await page.getByLabel('Режим сценария').selectOption('manual')
  await page.getByRole('button', {name: 'Рассчитать', exact: true}).click()
  await expect(page.getByText('Реальный расчёт')).toBeVisible({timeout: 30_000})
  await expect(page.getByText(/Главный фактор/)).toBeVisible()
  await expect(page.locator('tbody tr')).toHaveCount(4)

  await page.goto('/analysis?mode=history')
  await page.getByRole('button', {name: 'Сравнить сохранённые расчёты'}).click()
  await expect(page.getByText('Мост изменения NPV')).toBeVisible()
  await expect(page.getByText(/Сравниваются две версии одного портфеля/)).toBeVisible()
  await expect(page.getByText(/Главный фактор/)).toBeVisible()
})

const scenarioLabels: Record<string, string> = {
  parallel_down: 'Параллельное снижение ставок',
  parallel_up: 'Параллельное повышение ставок',
  stress: 'Стрессовый прогноз ставки',
}

export function formatScenarioName(code: string): string {
  return scenarioLabels[code] || code
}

export function formatScenarioText(text: string): string {
  return Object.entries(scenarioLabels).reduce(
    (result, [code, label]) => result.replaceAll(code, label),
    text,
  )
}

export type CurveSummary = {
  id: string
  source: string
  trade_date: string
  data_hash: string
}

const curveSourceLabels: Record<string, string> = {
  quantum_live: 'Получено из модуля кривых',
  quantum_cached: 'Сохранённый снимок из модуля кривых',
  verified_external: 'Проверенный внешний источник',
  educational_reference: 'Учебный источник',
}

export function formatCurveSource(source: string): string {
  return curveSourceLabels[source] || source
}

export function uniqueCurveSnapshots<T extends CurveSummary>(items: T[]): T[] {
  const seen = new Set<string>()
  return items.filter(item => {
    const key = `${item.trade_date}\u0000${item.source}\u0000${item.data_hash || item.id}`
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

import { describe, expect, it } from 'vitest'
import { formatCurveSource, uniqueCurveSnapshots, type CurveSummary } from './curves'

describe('curve snapshot list', () => {
  it('collapses identical snapshots while preserving distinct curves', () => {
    const curves: CurveSummary[] = [
      {id: 'newest', trade_date: '2026-11-20', source: 'quantum_live', data_hash: 'same'},
      {id: 'older', trade_date: '2026-11-20', source: 'quantum_live', data_hash: 'same'},
      {id: 'cached', trade_date: '2026-11-20', source: 'quantum_cached', data_hash: 'same'},
      {id: 'changed', trade_date: '2026-11-20', source: 'quantum_live', data_hash: 'different'},
    ]

    expect(uniqueCurveSnapshots(curves).map(item => item.id)).toEqual(['newest', 'cached', 'changed'])
  })

  it('uses clear Russian labels for internal source codes', () => {
    expect(formatCurveSource('quantum_live')).toBe('Получено из модуля кривых')
    expect(formatCurveSource('quantum_cached')).toBe('Сохранённый снимок из модуля кривых')
  })
})

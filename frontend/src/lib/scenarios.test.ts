import { describe, expect, it } from 'vitest'
import { formatScenarioName, formatScenarioText } from './scenarios'

describe('scenario labels', () => {
  it('translates scenario codes for controls', () => {
    expect(formatScenarioName('parallel_down')).toBe('Параллельное снижение ставок')
    expect(formatScenarioName('parallel_up')).toBe('Параллельное повышение ставок')
    expect(formatScenarioName('stress')).toBe('Стрессовый прогноз ставки')
  })

  it('translates codes embedded in saved result text', () => {
    expect(formatScenarioText('Кривая MOEX: parallel_up; прогноз: stress'))
      .toBe('Кривая MOEX: Параллельное повышение ставок; прогноз: Стрессовый прогноз ставки')
  })
})

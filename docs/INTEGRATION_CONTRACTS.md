# Интеграционные контракты

Оба расчётных компонента хранятся в `services/` и собираются из локального кода.
Исходные ревизии и ссылки приведены в
[SOURCE_PROVENANCE.md](SOURCE_PROVENANCE.md).

## Движок денежных потоков

Backend запускает `cfgen` как локальный CLI-процесс без shell:

```text
cfgen run --deals deals.csv --rates key_rate.csv \
  --report-date YYYY-MM-DD --curves curves.csv --scenario base
```

- сделки передаются в UTF-8 CSV;
- история и прогноз CBKEY1M указываются в долях;
- результат состоит из `cashflow.csv` и `errors.csv`;
- `error` исключает сделку, `warning` сохраняет её расчёт;
- при неполном множестве рассчитанных сделок backend возвращает `partial` или
  `failed`, а не полный NPV.

Для прогноза без колонки `scenario` аргумент `--scenario` не передаётся.

## Сервис процентных кривых

Сервис доступен внутри Compose по `http://quantum:8000`. Основные маршруты:

- `GET /health`;
- `POST /api/v1/curves/calculate`;
- `GET /api/v1/curves/latest`;
- `GET /api/v1/exports/curves/{id}/moex.csv`.

Экспорт содержит `trade_date,scenario,tenor_years,rate`. Backend нормализует
проценты в доли и сохраняет снимок, даты, исходный SHA и hash данных.

## API NPV Analytics

- история CBKEY1M: `POST /api/data/key-rates/import`;
- прогноз CBKEY1M: `POST /api/data/key-rate-forecasts`;
- построение и импорт кривых: `POST /api/curves/calculate` и
  `POST /api/curves/refresh`;
- расчёт портфеля: `POST /api/portfolios/{id}/calculate`;
- рыночный сценарий: `POST /api/analysis/market-scenario`;
- договорный многофакторный сценарий: `POST /api/analysis/scenario`;
- новая историческая версия портфеля: `POST /api/portfolios/{id}/versions/import`;
- исторический мост: `POST /api/analysis/historical`;
- состояние фоновой операции: `GET /api/runs/{id}`.

Формулы дисконтирования и правила сценариев описаны в
[FINANCIAL_METHODOLOGY.md](FINANCIAL_METHODOLOGY.md).

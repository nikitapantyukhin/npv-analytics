# Сервис процентных кривых

Локальный FastAPI-сервис построения кривой MOEX и процентных сценариев. Корневой
`docker-compose.yml` запускает его как сервис `quantum` с отдельной PostgreSQL-базой.

## Состав

- `src/` — API, доменная логика, хранение и фоновые задачи;
- `tests/` — модульные и API-тесты;
- `certificates/` — доверенные сертификаты, необходимые контейнеру для MOEX;
- `Dockerfile` и `pyproject.toml` — сборка и зависимости сервиса.

Демо-выгрузки, Airflow и отдельные Compose-файлы исходного проекта удалены: они
не используются корневым приложением.

## Проверка

```bash
PYTHONPATH=services/curve-engine/src \
  .venv/bin/pytest services/curve-engine/tests
```

Исходная ревизия указана в
[docs/SOURCE_PROVENANCE.md](../../docs/SOURCE_PROVENANCE.md).

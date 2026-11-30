# Движок денежных потоков

Локальная копия Rust-движка, используемая backend NPV Analytics для расчёта
денежных потоков. Проект не подключён как Git submodule и собирается из этого
каталога в `backend/Dockerfile`.

## Состав

- `engine/` — workspace Rust с библиотекой `cfcore` и CLI `cfgen`;
- `testdata/` — входные CSV и эталоны, необходимые тестам движка и backend.

Отдельные web-интерфейсы, отчёты, скриншоты и CI исходного репозитория удалены:
они не участвуют в работе NPV Analytics.

## Проверка

```bash
cd services/cashflow-engine/engine
cargo test --locked
```

Исходная ревизия указана в
[docs/SOURCE_PROVENANCE.md](../../docs/SOURCE_PROVENANCE.md).

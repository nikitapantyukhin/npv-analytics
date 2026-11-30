FROM rust:1.85.0-bookworm AS cfgen-builder
COPY services/cashflow-engine/engine /src/cashflow-engine/engine
WORKDIR /src/cashflow-engine/engine
RUN cargo build --locked --release -p cfgen

FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY backend /app
RUN pip install --no-cache-dir .
COPY --from=cfgen-builder /src/cashflow-engine/engine/target/release/cfgen /opt/cfgen/cfgen
RUN useradd --create-home --uid 10001 npv && mkdir -p /app/artifacts && chown -R npv:npv /app /opt/cfgen
USER npv
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

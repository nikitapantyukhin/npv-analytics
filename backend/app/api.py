from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, FastAPI, File, Form, Query, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.calculations import (
    create_calculation_run, create_market_scenario, create_quantum_run, refresh_quantum, run_discount_scenario,
)
from app.core.config import get_settings
from app.core.errors import DomainError, domain_error_handler
from app.db import Base, engine, get_db
from app.diagnostics import DiagnosticCheck, run_integration_checks
from app.domain.generator import NOSNITCHES_HEADERS, validate_deal_rows
from app.integrations.cashflow import CashflowEngineAdapter
from app.integrations.curves import QuantumCurvesAdapter
from app.market_data import (
    MAX_INDICATOR_CSV_BYTES, dataset_payload, discount_points, import_indicator_dataset, snapshot_scenarios,
)
from app.models import (
    AuditEvent,
    CalculationRun,
    CashflowEvent,
    Deal,
    IndicatorDataset,
    MarketDataSnapshot,
    Portfolio,
    PortfolioVersion,
    StoredArtifact,
    ValidationIssue,
)
from app.readouts import discount_breakdown, historical_comparison, list_valuations
from app.schemas import CalculateRequest, CurveImportRequest, GeneratorRequest, HistoricalCompareRequest, MarketScenarioRequest, QuantumCalculationRequest, ScenarioRequest
from app.services import create_generation_run, delete_portfolio, import_curve, latest_version


router = APIRouter(prefix="/api")


def run_payload(run: CalculationRun) -> dict:
    return {
        "run_id": run.id,
        "type": run.run_type,
        "status": run.status,
        "stage": run.stage,
        "portfolio_version_id": run.portfolio_version_id,
        "market_snapshot_id": run.market_snapshot_id,
        "method_version": run.method_version,
        "engine_sha": run.engine_sha,
        "inputs": run.inputs,
        "valuation_date": run.valuation_date,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "error_summary": run.error_summary,
        "result": run.result,
    }


@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict:
    db.scalar(select(func.count(Portfolio.id)))
    return {"status": "ok", "database": "ok", "version": "0.1.0", "time": datetime.now(timezone.utc)}


@router.get("/capabilities")
def capabilities(db: Session = Depends(get_db)) -> dict:
    settings = get_settings()
    cashflow = CashflowEngineAdapter()
    quantum = QuantumCurvesAdapter().healthcheck()
    valuation_dates = db.scalar(
        select(func.count(func.distinct(CalculationRun.valuation_date)))
        .where(CalculationRun.run_type == "valuation", CalculationRun.status == "succeeded", CalculationRun.market_snapshot_id.is_not(None))
    ) or 0
    return {
        "capabilities": [
            {"code": "generator", "name": "Генератор сделок", "status": "Работает", "reason": "Детерминированный генератор и серверная валидация доступны"},
            {"code": "cashflows", "name": "Расчёт денежных потоков", "status": "Работает" if cashflow.available() else "Ожидает интеграции", "reason": None if cashflow.available() else f"Бинарник cfgen не найден по пути {settings.cfgen_bin}"},
            {"code": "curves", "name": "Кривые QuantumTeam", "status": "Работает" if quantum.ok else "Ожидает интеграции", "reason": None if quantum.ok else f"HTTP API {settings.quantum_base_url} недоступен: {quantum.error}"},
            {"code": "valuation", "name": "PV / NPV", "status": "Работает", "reason": "Годовое эффективное дисконтирование ACT/365 для срочных кривых Quantum, требуется полное покрытие потоков"},
            {"code": "scenario_discount", "name": "Сценарный сдвиг дисконтной кривой", "status": "Работает", "reason": "CF переиспользуются, DF и PV пересчитываются"},
            {"code": "scenario_multifactor", "name": "Многофакторный анализ", "status": "Работает", "reason": "Ставка, объём и срок пересчитываются через cfgen; waterfall телескопируется"},
            {"code": "historical", "name": "Сравнение NPV на две даты", "status": "Работает" if valuation_dates >= 2 else "Ожидает данных", "reason": "Сравнивает сохранённые NPV, PV и остатки портфелей"},
            {"code": "llm_chat", "name": "LLM-чат", "status": "Запланировано", "reason": "Не входит в третий спринт"},
        ],
        "revisions": {"nosnitches": settings.nosnitches_sha, "quantum": settings.quantum_sha},
    }


@router.post("/portfolios/generate", status_code=status.HTTP_202_ACCEPTED)
def generate_portfolio(payload: GeneratorRequest, db: Session = Depends(get_db)) -> dict:
    return run_payload(create_generation_run(db, payload))


def _validate_portfolio_csv(content: bytes) -> tuple[list[dict], date, str, list[dict]]:
    if len(content) > 20 * 1024 * 1024:
        raise DomainError("FILE_TOO_LARGE", "Максимальный размер CSV — 20 МБ", status_code=413)
    try:
        text = content.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text)))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise DomainError("BAD_CSV", "Не удалось прочитать CSV в UTF-8", details={"error": str(exc)}) from exc
    missing_headers = [header for header in NOSNITCHES_HEADERS[:-1] if header not in (rows[0].keys() if rows else [])]
    issues = validate_deal_rows(rows)
    if missing_headers:
        issues.append({"severity": "error", "code": "MISSING_HEADERS", "field": None, "message": f"Отсутствуют колонки: {', '.join(missing_headers)}"})
    if not rows or any(item["severity"] == "error" for item in issues):
        raise DomainError("IMPORT_VALIDATION_FAILED", "CSV не прошёл серверную валидацию", details={"issues": issues})
    try:
        report_date = date.fromisoformat(rows[0]["report_dttm"])
        for number, row in enumerate(rows, start=2):
            if row["report_dttm"] != report_date.isoformat():
                raise ValueError(f"Строка {number}: report_dttm должен совпадать с общей датой оценки {report_date}")
    except (TypeError, ValueError) as exc:
        raise DomainError("INVALID_REPORT_DATE", f"Проверьте колонку report_dttm: {exc}") from exc
    digest = hashlib.sha256(content).hexdigest()
    return rows, report_date, digest, issues


def _store_imported_version(
    db: Session,
    rows: list[dict],
    report_date: date,
    digest: str,
    filename: str | None,
    *,
    name: str | None = None,
    portfolio_id: str | None = None,
) -> tuple[Portfolio, PortfolioVersion]:
    if portfolio_id:
        portfolio = db.get(Portfolio, portfolio_id)
        if portfolio is None:
            raise DomainError("PORTFOLIO_NOT_FOUND", "Портфель не найден", status_code=404)
        latest = latest_version(db, portfolio_id)
        if report_date <= latest.valuation_date:
            raise DomainError("VERSION_DATE_ORDER", "Дата новой версии должна быть позже текущей даты портфеля", status_code=409)
        version_no = latest.version_no + 1
    else:
        kinds = {"credit" if Decimal(row["current_principal_amt"]) > 0 else "deposit" for row in rows}
        portfolio_type = next(iter(kinds)) if len(kinds) == 1 else "mixed"
        portfolio = Portfolio(name=name or "Импортированный портфель", portfolio_type=portfolio_type)
        db.add(portfolio)
        db.flush()
        version_no = 1
    version = PortfolioVersion(
        portfolio_id=portfolio.id, version_no=version_no, valuation_date=report_date,
        config_hash=digest, seed=0, generator_version="csv-import/1.0",
        config={"source_filename": filename, "sha256": digest},
    )
    db.add(version)
    db.flush()
    for row in rows:
        principal = Decimal(row["current_principal_amt"])
        db.add(Deal(portfolio_version_id=version.id, business_deal_id=row["deal_id"], kind="credit" if principal > 0 else "deposit", discriminator=row["discriminator"], rate_type=row["rate_type_cd"], principal=principal, interest_rate=Decimal(row["interest_rate"]), deal_date=date.fromisoformat(row["deal_dttm"]), maturity_date=date.fromisoformat(row["maturity_dttm"]), raw_fields=row))
    db.commit()
    return portfolio, version


@router.post("/portfolios/import", status_code=status.HTTP_201_CREATED)
async def import_portfolio(
    file: UploadFile = File(...),
    name: str = Query(default="Импортированный портфель", min_length=1, max_length=200),
    db: Session = Depends(get_db),
) -> dict:
    content = await file.read(20 * 1024 * 1024 + 1)
    rows, report_date, digest, issues = _validate_portfolio_csv(content)
    portfolio, version = _store_imported_version(
        db, rows, report_date, digest, file.filename, name=name,
    )
    return {"portfolio_id": portfolio.id, "version_id": version.id, "rows": len(rows), "sha256": digest, "issues": issues}


@router.post("/portfolios/{portfolio_id}/versions/import", status_code=status.HTTP_201_CREATED)
async def import_portfolio_version(
    portfolio_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict:
    content = await file.read(20 * 1024 * 1024 + 1)
    rows, report_date, digest, issues = _validate_portfolio_csv(content)
    portfolio, version = _store_imported_version(
        db, rows, report_date, digest, file.filename, portfolio_id=portfolio_id,
    )
    return {
        "portfolio_id": portfolio.id, "version_id": version.id, "version_no": version.version_no,
        "rows": len(rows), "sha256": digest, "issues": issues,
    }


@router.get("/portfolios")
def list_portfolios(db: Session = Depends(get_db)) -> list[dict]:
    portfolios = db.scalars(select(Portfolio).order_by(Portfolio.created_at.desc())).all()
    result = []
    for portfolio in portfolios:
        version = latest_version(db, portfolio.id)
        counts = dict(db.execute(select(Deal.kind, func.count(Deal.id)).where(Deal.portfolio_version_id == version.id).group_by(Deal.kind)).all())
        last_run = db.scalar(select(CalculationRun).where(CalculationRun.portfolio_version_id == version.id, CalculationRun.run_type.in_(["valuation", "scenario"])).order_by(CalculationRun.created_at.desc()).limit(1))
        result.append({"id": portfolio.id, "name": portfolio.name, "portfolio_type": portfolio.portfolio_type, "created_at": portfolio.created_at, "version": {"id": version.id, "version_no": version.version_no, "valuation_date": version.valuation_date, "seed": version.seed, "generator_version": version.generator_version, "deal_count": sum(counts.values()), "credit_count": counts.get("credit", 0), "deposit_count": counts.get("deposit", 0)}, "last_run": run_payload(last_run) if last_run else None})
    return result


@router.get("/portfolios/{portfolio_id}")
def get_portfolio(portfolio_id: str, db: Session = Depends(get_db)) -> dict:
    portfolio = db.get(Portfolio, portfolio_id)
    if not portfolio:
        raise DomainError("PORTFOLIO_NOT_FOUND", "Портфель не найден", status_code=404)
    version = latest_version(db, portfolio_id)
    stats = db.execute(select(Deal.kind, func.count(Deal.id), func.sum(Deal.principal)).where(Deal.portfolio_version_id == version.id).group_by(Deal.kind)).all()
    runs = db.scalars(select(CalculationRun).where(CalculationRun.portfolio_version_id == version.id).order_by(CalculationRun.created_at.desc()).limit(20)).all()
    return {"id": portfolio.id, "name": portfolio.name, "portfolio_type": portfolio.portfolio_type, "created_at": portfolio.created_at, "version": {"id": version.id, "version_no": version.version_no, "valuation_date": version.valuation_date, "config_hash": version.config_hash, "seed": version.seed, "generator_version": version.generator_version, "config": version.config}, "stats": [{"kind": kind, "count": count, "principal": str(principal)} for kind, count, principal in stats], "runs": [run_payload(run) for run in runs]}


@router.delete("/portfolios/{portfolio_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_portfolio(portfolio_id: str, db: Session = Depends(get_db)) -> Response:
    delete_portfolio(db, portfolio_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/portfolios/{portfolio_id}/deals")
def list_deals(
    portfolio_id: str,
    search: str | None = None,
    kind: str | None = Query(default=None, pattern="^(credit|deposit)$"),
    rate_type: str | None = Query(default=None, pattern="^(FIXED|FLOAT)$"),
    discriminator: str | None = Query(default=None, pattern="^(ANN|RGM|SIMPLE)$"),
    validation_status: str | None = Query(default=None, pattern="^(valid|warning|error)$"),
    sort: str = Query(default="business_deal_id", pattern="^(business_deal_id|principal|maturity_date|interest_rate)$"),
    direction: str = Query(default="asc", pattern="^(asc|desc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    version = latest_version(db, portfolio_id)
    statement = select(Deal).where(Deal.portfolio_version_id == version.id)
    if search:
        pattern = f"%{search[:100]}%"
        statement = statement.where(or_(
            Deal.business_deal_id.ilike(pattern), Deal.kind.ilike(pattern), Deal.raw_fields["product"].as_string().ilike(pattern),
        ))
    if kind:
        statement = statement.where(Deal.kind == kind)
    if rate_type:
        statement = statement.where(Deal.rate_type == rate_type)
    if discriminator:
        statement = statement.where(Deal.discriminator == discriminator)
    if validation_status:
        statement = statement.where(Deal.validation_status == validation_status)
    count = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
    column = getattr(Deal, sort)
    statement = statement.order_by(column.desc() if direction == "desc" else column.asc(), Deal.id).offset((page - 1) * page_size).limit(page_size)
    deals = db.scalars(statement).all()
    return {"items": [{"id": deal.id, "deal_id": deal.business_deal_id, "kind": deal.kind, "discriminator": deal.discriminator, "rate_type": deal.rate_type, "principal": str(deal.principal), "interest_rate": str(deal.interest_rate), "deal_date": deal.deal_date, "maturity_date": deal.maturity_date, "validation_status": deal.validation_status} for deal in deals], "page": page, "page_size": page_size, "total": count, "pages": (count + page_size - 1) // page_size}


@router.get("/portfolios/{portfolio_id}/export")
def export_portfolio(portfolio_id: str, db: Session = Depends(get_db)) -> StreamingResponse:
    version = latest_version(db, portfolio_id)
    deals = db.scalars(select(Deal).where(Deal.portfolio_version_id == version.id).order_by(Deal.business_deal_id)).all()
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=NOSNITCHES_HEADERS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows([deal.raw_fields for deal in deals])
    return StreamingResponse(iter([stream.getvalue()]), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="portfolio-{portfolio_id}.csv"'})


@router.post("/portfolios/{portfolio_id}/calculate", status_code=status.HTTP_202_ACCEPTED)
def calculate_portfolio(portfolio_id: str, payload: CalculateRequest, db: Session = Depends(get_db)) -> dict:
    return run_payload(create_calculation_run(db, portfolio_id, payload))


def _find_deal(db: Session, deal_id: str) -> Deal:
    deal = db.scalar(select(Deal).where(or_(Deal.id == deal_id, Deal.business_deal_id == deal_id)).order_by(Deal.id.desc()).limit(1))
    if not deal:
        raise DomainError("DEAL_NOT_FOUND", "Сделка не найдена", status_code=404)
    return deal


@router.get("/deals/{deal_id}")
def get_deal(deal_id: str, db: Session = Depends(get_db)) -> dict:
    deal = _find_deal(db, deal_id)
    version = db.get(PortfolioVersion, deal.portfolio_version_id)
    run = db.scalar(
        select(CalculationRun)
        .where(CalculationRun.portfolio_version_id == version.id, CalculationRun.run_type == "valuation", CalculationRun.status == "succeeded")
        .order_by(CalculationRun.created_at.desc()).limit(1)
    )
    valuation = (run.result or {}).get("by_deal", {}).get(deal.business_deal_id) if run else None
    return {"id": deal.id, "deal_id": deal.business_deal_id, "portfolio_id": version.portfolio_id, "version_id": version.id, "kind": deal.kind, "discriminator": deal.discriminator, "rate_type": deal.rate_type, "principal": str(deal.principal), "interest_rate": str(deal.interest_rate), "deal_date": deal.deal_date, "maturity_date": deal.maturity_date, "raw_fields": deal.raw_fields, "validation_status": deal.validation_status, "valuation": valuation}


@router.get("/deals/{deal_id}/cashflows")
def get_deal_cashflows(deal_id: str, run_id: str | None = None, db: Session = Depends(get_db)) -> dict:
    deal = _find_deal(db, deal_id)
    if run_id is None:
        run_id = db.scalar(select(CashflowEvent.run_id).where(CashflowEvent.deal_id == deal.id).order_by(CashflowEvent.id.desc()).limit(1))
    events = db.scalars(select(CashflowEvent).where(CashflowEvent.deal_id == deal.id, CashflowEvent.run_id == run_id).order_by(CashflowEvent.event_order)).all() if run_id else []
    return {"run_id": run_id, "items": [{"event_order": item.event_order, "payment_date": item.payment_date, "payment_type": item.payment_type, "stream": item.stream, "amount": str(item.amount), "principal_before": str(item.principal_before) if item.principal_before is not None else None, "principal_after": str(item.principal_after) if item.principal_after is not None else None, "rate": str(item.rate) if item.rate is not None else None, "base_rate": str(item.base_rate) if item.base_rate is not None else None} for item in events]}


@router.get("/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db)) -> dict:
    run = db.get(CalculationRun, run_id)
    if not run:
        raise DomainError("RUN_NOT_FOUND", "Запуск не найден", status_code=404)
    return run_payload(run)


@router.get("/runs/{run_id}/results")
def get_run_results(run_id: str, db: Session = Depends(get_db)) -> dict:
    run = db.get(CalculationRun, run_id)
    if not run:
        raise DomainError("RUN_NOT_FOUND", "Запуск не найден", status_code=404)
    if run.status in {"queued", "running"}:
        return Response(status_code=status.HTTP_202_ACCEPTED, content=json.dumps(run_payload(run), default=str), media_type="application/json")
    return {"run_id": run.id, "status": run.status, "result": run.result, "error_summary": run.error_summary}


@router.get("/runs")
def list_runs(limit: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db)) -> list[dict]:
    return [run_payload(run) for run in db.scalars(select(CalculationRun).order_by(CalculationRun.created_at.desc()).limit(limit)).all()]


@router.get("/runs/{run_id}/discount")
def get_run_discount(
    run_id: str,
    alternative_id: str | None = None,
    scenario: str = "base",
    deal_id: str | None = None,
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
) -> dict:
    return discount_breakdown(db, run_id, alternative_id, scenario, deal_id, page)


def snapshot_payload(snapshot: MarketDataSnapshot) -> dict:
    return {
        "id": snapshot.id, "source": snapshot.source, "external_id": snapshot.external_id,
        "trade_date": snapshot.trade_date, "retrieved_at": snapshot.retrieved_at,
        "curve_type": snapshot.curve_type, "scenario": snapshot.scenario,
        "scenarios": snapshot_scenarios(snapshot), "convention": snapshot.convention,
        "data_hash": snapshot.data_hash, "source_sha": snapshot.source_sha, "point_count": len(snapshot.points),
    }


@router.get("/curves")
def list_curves(db: Session = Depends(get_db)) -> list[dict]:
    snapshots = db.scalars(select(MarketDataSnapshot).order_by(MarketDataSnapshot.trade_date.desc(), MarketDataSnapshot.retrieved_at.desc()))
    return [snapshot_payload(snapshot) for snapshot in snapshots]


@router.get("/curves/{snapshot_id}")
def get_curve(snapshot_id: str, scenario: str = "base", db: Session = Depends(get_db)) -> dict:
    snapshot = db.get(MarketDataSnapshot, snapshot_id)
    if not snapshot:
        raise DomainError("SNAPSHOT_NOT_FOUND", "Снимок кривой не найден", status_code=404)
    base_by_tenor = {point.tenor_years: point for point in snapshot.points}
    points = []
    for point in sorted(discount_points(snapshot, scenario), key=lambda item: item.tenor_years):
        base = base_by_tenor[point.tenor_years]
        shift = base.shift_bp if scenario == snapshot.scenario else (point.rate_decimal - base.rate_decimal) * 10_000
        points.append({
            "bucket_code": base.bucket_code, "tenor_years": str(point.tenor_years),
            "rate_decimal": str(point.rate_decimal), "rate_percent": str(point.rate_decimal * 100),
            "shift_bp": str(shift) if shift is not None else None,
        })
    return {**snapshot_payload(snapshot), "scenario": scenario, "points": points}


@router.post("/curves/import", status_code=status.HTTP_201_CREATED)
def import_curve_endpoint(payload: CurveImportRequest, db: Session = Depends(get_db)) -> dict:
    return snapshot_payload(import_curve(db, payload))


@router.post("/curves/refresh", status_code=status.HTTP_201_CREATED)
def refresh_curve(db: Session = Depends(get_db)) -> dict:
    return snapshot_payload(refresh_quantum(db))


@router.post("/curves/calculate", status_code=status.HTTP_202_ACCEPTED)
def calculate_curve(payload: QuantumCalculationRequest | None = None, db: Session = Depends(get_db)) -> dict:
    return run_payload(create_quantum_run(db, payload.trade_date if payload else None))


@router.get("/curves/scenarios/available")
def curve_scenarios() -> dict:
    result = QuantumCurvesAdapter().list_scenarios()
    return {"status": "available" if result.ok else "unavailable", "items": result.data if result.ok else [], "reason": result.error}


@router.post("/analysis/scenario", status_code=status.HTTP_202_ACCEPTED)
def scenario_analysis(payload: ScenarioRequest, db: Session = Depends(get_db)) -> dict:
    return run_payload(run_discount_scenario(db, payload))


@router.post("/analysis/market-scenario", status_code=status.HTTP_202_ACCEPTED)
def market_scenario(payload: MarketScenarioRequest, db: Session = Depends(get_db)) -> dict:
    return run_payload(create_market_scenario(db, payload))


@router.post("/analysis/historical", response_model=None)
def historical_analysis(payload: HistoricalCompareRequest | None = None, db: Session = Depends(get_db)) -> dict | Response:
    if payload and payload.first_run_id and payload.last_run_id:
        return historical_comparison(db, payload.first_run_id, payload.last_run_id)
    return Response(status_code=409, media_type="application/json", content=json.dumps({"code": "HISTORICAL_SNAPSHOTS_MISSING", "message": "Для исторического анализа нужны два полных снимка портфеля, кривой и денежных потоков, а также подтверждённая методика эффекта времени.", "details": {"required": ["portfolio_snapshot_start", "portfolio_snapshot_end", "curve_start", "curve_end", "cashflows_start", "cashflows_end", "time_effect_method"]}, "retryable": False}, ensure_ascii=False))


@router.get("/analysis/valuations")
def valuations(portfolio_id: str | None = None, db: Session = Depends(get_db)) -> list[dict]:
    return list_valuations(db, portfolio_id)


@router.get("/analysis/{analysis_id}")
def get_analysis(analysis_id: str, db: Session = Depends(get_db)) -> dict:
    run = db.get(CalculationRun, analysis_id)
    if not run or run.run_type != "scenario":
        raise DomainError("ANALYSIS_NOT_FOUND", "Сценарный анализ не найден", status_code=404)
    return run_payload(run)


@router.post("/data/key-rates/import", status_code=status.HTTP_201_CREATED)
def import_key_rates(
    file: UploadFile = File(...),
    source: str = Form(default="Загруженный CSV истории", min_length=1, max_length=200),
    db: Session = Depends(get_db),
) -> dict:
    dataset = import_indicator_dataset(
        db, file.file.read(MAX_INDICATOR_CSV_BYTES + 1), kind="history",
        filename=file.filename or "key_rate.csv", source=source,
    )
    db.commit()
    return dataset_payload(dataset)


@router.post("/data/key-rate-forecasts", status_code=status.HTTP_201_CREATED)
def import_key_rate_forecast(
    file: UploadFile = File(...),
    source: str = Form(min_length=1, max_length=200),
    valuation_date: date = Form(...),
    db: Session = Depends(get_db),
) -> dict:
    dataset = import_indicator_dataset(
        db, file.file.read(MAX_INDICATOR_CSV_BYTES + 1), kind="forecast",
        filename=file.filename or "curves.csv", source=source, valuation_date=valuation_date,
    )
    db.commit()
    return dataset_payload(dataset)


def _list_indicator_datasets(db: Session, kind: str) -> list[dict]:
    return [dataset_payload(dataset) for dataset in db.scalars(
        select(IndicatorDataset).where(IndicatorDataset.kind == kind).order_by(IndicatorDataset.created_at.desc())
    )]


@router.get("/data/key-rates")
def list_key_rates(db: Session = Depends(get_db)) -> list[dict]:
    return _list_indicator_datasets(db, "history")


@router.get("/data/key-rate-forecasts")
def list_key_rate_forecasts(db: Session = Depends(get_db)) -> list[dict]:
    return _list_indicator_datasets(db, "forecast")


@router.get("/integrations/status")
def integration_status() -> dict:
    settings = get_settings()
    cashflow = CashflowEngineAdapter()
    quantum = QuantumCurvesAdapter().healthcheck()
    return {"checked_at": datetime.now(timezone.utc), "nosnitches": {"status": "Доступно" if cashflow.available() else "Недоступно", "available": cashflow.available(), "sha": settings.nosnitches_sha, "binary": str(cashflow.binary), "checksum": cashflow.checksum()}, "quantum": {"status": "Доступно" if quantum.ok else "Недоступно", "available": quantum.ok, "sha": settings.quantum_sha, "base_url": settings.quantum_base_url, "response": quantum.data, "error": quantum.error}}


@router.post("/integrations/smoke-test")
def smoke_test(check: DiagnosticCheck = "full", db: Session = Depends(get_db)) -> dict:
    return run_integration_checks(db, check)


@router.get("/validation-issues")
def validation_issues(
    limit: int = Query(default=200, ge=1, le=1000),
    run_id: str | None = None,
    deal_id: str | None = None,
    db: Session = Depends(get_db),
) -> list[dict]:
    statement = select(ValidationIssue).order_by(ValidationIssue.created_at.desc()).limit(limit)
    if run_id:
        statement = statement.where(ValidationIssue.run_id == run_id)
    if deal_id:
        statement = statement.where(ValidationIssue.deal_id == deal_id)
    issues = db.scalars(statement).all()
    return [{"id": item.id, "run_id": item.run_id, "deal_id": item.deal_id, "severity": item.severity, "code": item.code, "field": item.field, "message": item.message, "source": item.source, "created_at": item.created_at} for item in issues]


@router.get("/audit-events")
def audit_events(limit: int = Query(default=200, ge=1, le=1000), db: Session = Depends(get_db)) -> list[dict]:
    events = db.scalars(select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(limit)).all()
    return [{"id": item.id, "level": item.level, "module": item.module, "code": item.code, "message": item.message, "details": item.details, "created_at": item.created_at} for item in events]


@router.get("/artifacts/{artifact_id}/download")
def download_artifact(artifact_id: str, db: Session = Depends(get_db)) -> FileResponse:
    artifact = db.get(StoredArtifact, artifact_id)
    if not artifact:
        raise DomainError("ARTIFACT_NOT_FOUND", "Артефакт не найден", status_code=404)
    root = get_settings().artifacts_dir.resolve()
    path = (root / artifact.relative_path).resolve()
    if root not in path.parents or not path.is_file():
        raise DomainError("ARTIFACT_UNAVAILABLE", "Файл артефакта недоступен", status_code=404)
    return FileResponse(path, filename=artifact.filename, media_type="application/octet-stream")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    get_settings().artifacts_dir.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="NPV Analytics API", version="0.1.0", lifespan=lifespan)
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
    app.include_router(router)
    return app

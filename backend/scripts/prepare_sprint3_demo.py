from __future__ import annotations

import time
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.calculations import create_calculation_run, create_factor_scenario, create_market_scenario
from app.core.config import get_settings
from app.db import Base, SessionLocal, engine
from app.domain.generator import config_hash, generate_deals
from app.domain.valuation import EFFECTIVE_ACT365
from app.market_data import QUANTUM_TERM_CURVE, import_indicator_dataset
from app.models import CurvePoint, Deal, MarketDataSnapshot, Portfolio, PortfolioVersion
from app.schemas import CalculateRequest, GeneratorRequest, MarketScenarioRequest, ScenarioRequest
from app.services import stable_hash


DEMO_NAME = "Демо третьего спринта"
TENORS = (
    Decimal("0.002739726"), Decimal("0.083333333"), Decimal("0.25"), Decimal("0.5"),
    Decimal("1"), Decimal("2"), Decimal("3"), Decimal("5"), Decimal("7"),
    Decimal("10"), Decimal("15"), Decimal("20"), Decimal("30"),
)


def demo_snapshot(db, trade_date: date, level: Decimal) -> MarketDataSnapshot:
    external_id = f"sprint3-demo-{trade_date.isoformat()}"
    existing = db.scalar(select(MarketDataSnapshot).where(MarketDataSnapshot.external_id == external_id))
    if existing:
        return existing
    base = [(tenor, level + Decimal("0.012") * tenor / Decimal("30")) for tenor in TENORS]
    snapshot = MarketDataSnapshot(
        source="quantum_cached",
        external_id=external_id,
        trade_date=trade_date,
        curve_type=QUANTUM_TERM_CURVE,
        convention=EFFECTIVE_ACT365,
        rate_unit_source="decimal",
        data_hash=stable_hash({"date": trade_date, "level": level}),
        source_sha=get_settings().quantum_sha,
        raw_response={
            "snapshot": {"id": external_id, "status": "built", "trade_date": trade_date.isoformat()},
            "demo": True,
            "scenarios": {
                "parallel_up": [
                    {"tenor_years": str(tenor), "rate_decimal": str(rate + Decimal("0.01"))}
                    for tenor, rate in base
                ],
                "parallel_down": [
                    {"tenor_years": str(tenor), "rate_decimal": str(rate - Decimal("0.01"))}
                    for tenor, rate in base
                ],
            },
        },
        points=[
            CurvePoint(bucket_code=f"{tenor}y", tenor_years=tenor, rate_decimal=rate)
            for tenor, rate in base
        ],
    )
    db.add(snapshot)
    db.flush()
    return snapshot


def store_version(db, portfolio: Portfolio, config: GeneratorRequest, version_no: int) -> PortfolioVersion:
    rows, _ = generate_deals(config)
    version = PortfolioVersion(
        portfolio_id=portfolio.id,
        version_no=version_no,
        valuation_date=config.valuation_date,
        config_hash=config_hash(config),
        seed=config.seed,
        generator_version=get_settings().generator_version,
        config={**config.model_dump(mode="json"), "demo": True},
    )
    db.add(version)
    db.flush()
    for row in rows:
        principal = Decimal(row["current_principal_amt"])
        db.add(Deal(
            portfolio_version_id=version.id,
            business_deal_id=row["deal_id"],
            kind="credit" if principal > 0 else "deposit",
            discriminator=row["discriminator"],
            rate_type=row["rate_type_cd"],
            principal=principal,
            interest_rate=Decimal(row["interest_rate"]),
            deal_date=date.fromisoformat(row["deal_dttm"]),
            maturity_date=date.fromisoformat(row["maturity_dttm"]),
            raw_fields=row,
        ))
    db.flush()
    return version


def wait_for_run(run_id: str, timeout: int = 180) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with SessionLocal() as db:
            from app.models import CalculationRun
            run = db.get(CalculationRun, run_id)
            if run and run.status not in {"queued", "running"}:
                if run.status != "succeeded":
                    raise RuntimeError(f"Запуск {run_id} завершился со статусом {run.status}: {run.error_summary}")
                return run.result or {}
        time.sleep(0.25)
    raise TimeoutError(f"Запуск {run_id} не завершился за {timeout} секунд")


def calculate(portfolio_id: str, snapshot_id: str, history_id: str, forecast_id: str) -> str:
    with SessionLocal() as db:
        run = create_calculation_run(db, portfolio_id, CalculateRequest(
            snapshot_id=snapshot_id,
            history_id=history_id,
            forecast_id=forecast_id,
        ))
        run_id = run.id
    wait_for_run(run_id)
    return run_id


def main() -> None:
    Base.metadata.create_all(bind=engine)
    first_date, last_date = date(2026, 10, 31), date(2026, 11, 30)
    with SessionLocal() as db:
        existing = db.scalar(select(Portfolio).where(Portfolio.name == DEMO_NAME))
        if existing:
            print(f"Демо уже подготовлено: portfolio_id={existing.id}")
            return
        first_snapshot = demo_snapshot(db, first_date, Decimal("0.145"))
        last_snapshot = demo_snapshot(db, last_date, Decimal("0.155"))
        history = import_indicator_dataset(
            db,
            b"indicator,date,rate\nCBKEY1M,2026-01-01,0.1600\nCBKEY1M,2026-10-31,0.1650\nCBKEY1M,2026-11-30,0.1700\n",
            kind="history", filename="demo-key-rate.csv", source="Локальный демо-набор Банка России",
        )
        first_forecast = import_indicator_dataset(
            db,
            b"indicator,date,rate,scenario\nCBKEY1M,2026-11-30,0.1650,base\nCBKEY1M,2026-11-30,0.1800,stress\nCBKEY1M,2027-10-31,0.1400,base\nCBKEY1M,2027-10-31,0.1650,stress\n",
            kind="forecast", filename="demo-forecast-first.csv", source="Локальный прогноз на первую дату",
            valuation_date=first_date,
        )
        last_forecast = import_indicator_dataset(
            db,
            b"indicator,date,rate,scenario\nCBKEY1M,2026-12-31,0.1700,base\nCBKEY1M,2026-12-31,0.1900,stress\nCBKEY1M,2027-11-30,0.1450,base\nCBKEY1M,2027-11-30,0.1700,stress\n",
            kind="forecast", filename="demo-forecast-last.csv", source="Локальный прогноз на вторую дату",
            valuation_date=last_date,
        )
        portfolio = Portfolio(name=DEMO_NAME, portfolio_type="mixed")
        db.add(portfolio)
        db.flush()
        common = dict(
            name=DEMO_NAME, portfolio_type="mixed", count=120, seed=202603,
            credit_share=70, fixed_share=60, prepayment_share=20, cap_floor_share=40,
            schedules={"ann": 40, "rgm": 35, "simple": 25},
            interest_periods={"monthly": 70, "quarterly": 20, "end_of_term": 10},
            min_term_months=12, max_term_months=120,
        )
        store_version(db, portfolio, GeneratorRequest(valuation_date=first_date, **common), 1)
        db.commit()
        portfolio_id = portfolio.id
        first_snapshot_id, last_snapshot_id = first_snapshot.id, last_snapshot.id
        history_id = history.id
        first_forecast_id, last_forecast_id = first_forecast.id, last_forecast.id

    first_run = calculate(portfolio_id, first_snapshot_id, history_id, first_forecast_id)

    with SessionLocal() as db:
        portfolio = db.get(Portfolio, portfolio_id)
        store_version(db, portfolio, GeneratorRequest(
            valuation_date=last_date,
            min_amount=Decimal("105000"), max_amount=Decimal("5250000"),
            min_rate_percent=Decimal("9"), max_rate_percent=Decimal("25"),
            min_float_margin_percent=Decimal("1.25"), max_float_margin_percent=Decimal("5.25"),
            **common,
        ), 2)
        db.commit()

    last_run = calculate(portfolio_id, last_snapshot_id, history_id, last_forecast_id)

    with SessionLocal() as db:
        market = create_market_scenario(db, MarketScenarioRequest(
            base_run_id=last_run, discount_scenario="parallel_up", indicator_scenario="stress",
        ))
        market_id = market.id
    wait_for_run(market_id)

    with SessionLocal() as db:
        factors = create_factor_scenario(db, ScenarioRequest(
            portfolio_id=portfolio_id,
            base_run_id=last_run,
            name="Демо: ставка, объём, срок и кривая",
            factors=[
                {"kind": "contract_rate_pp", "value": "1"},
                {"kind": "balance_percent", "value": "5"},
                {"kind": "term_months", "value": "3"},
                {"kind": "discount_shift_bp", "value": "100"},
            ],
        ))
        factor_id = factors.id
    wait_for_run(factor_id)

    print(f"Готово: portfolio_id={portfolio_id}")
    print(f"Исторические расчёты: {first_run}, {last_run}")
    print(f"Рыночный сценарий: {market_id}")
    print(f"Многофакторный сценарий: {factor_id}")


if __name__ == "__main__":
    main()

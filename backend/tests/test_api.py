from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.core.config import get_settings
from app.db import SessionLocal
from app.models import CalculationRun, CashflowEvent, Deal, Portfolio, PortfolioVersion, StoredArtifact, ValidationIssue


def payload(count: int = 10):
    return {"name": "API портфель", "portfolio_type": "mixed", "count": count, "valuation_date": str(date(2026, 11, 21)), "seed": 42, "credit_share": 70}


def test_health_and_capabilities(client):
    assert client.get("/api/health").status_code == 200
    response = client.get("/api/capabilities")
    assert response.status_code == 200
    assert any(item["code"] == "generator" and item["status"] == "Работает" for item in response.json()["capabilities"])


def test_generate_registry_and_deal_detail(client):
    generated = client.post("/api/portfolios/generate", json=payload()).json()
    assert generated["status"] == "succeeded"
    portfolio_id = generated["result"]["portfolio_id"]
    portfolios = client.get("/api/portfolios").json()
    assert portfolios[0]["version"]["deal_count"] == 10
    registry = client.get(f"/api/portfolios/{portfolio_id}/deals", params={"page_size": 5}).json()
    assert registry["total"] == 10
    detail = client.get(f"/api/deals/{registry['items'][0]['id']}")
    assert detail.status_code == 200
    assert detail.json()["portfolio_id"] == portfolio_id


def test_import_can_append_a_later_version_to_same_portfolio(client):
    generated = client.post("/api/portfolios/generate", json=payload(count=3)).json()
    portfolio_id = generated["result"]["portfolio_id"]
    exported = client.get(f"/api/portfolios/{portfolio_id}/export").text
    next_date = exported.replace("2026-11-21", "2026-11-22")

    imported = client.post(
        f"/api/portfolios/{portfolio_id}/versions/import",
        files={"file": ("next-date.csv", next_date.encode("utf-8"), "text/csv")},
    )

    assert imported.status_code == 201, imported.json()
    assert imported.json()["version_no"] == 2
    assert imported.json()["portfolio_id"] == portfolio_id
    portfolios = client.get("/api/portfolios").json()
    assert len(portfolios) == 1
    assert portfolios[0]["version"]["version_no"] == 2
    assert portfolios[0]["version"]["valuation_date"] == "2026-11-22"


def test_delete_portfolio_removes_dependent_data_and_artifacts(client):
    generated = client.post("/api/portfolios/generate", json=payload(count=2)).json()
    portfolio_id = generated["result"]["portfolio_id"]
    artifacts_root = get_settings().artifacts_dir.resolve()

    with SessionLocal() as db:
        version = db.scalar(select(PortfolioVersion).where(PortfolioVersion.portfolio_id == portfolio_id))
        deal = db.scalar(select(Deal).where(Deal.portfolio_version_id == version.id))
        run = CalculationRun(
            run_type="valuation",
            portfolio_version_id=version.id,
            valuation_date=version.valuation_date,
            status="running",
            stage="valuation",
            args_hash="delete-test",
        )
        db.add(run)
        db.flush()
        run_id = run.id
        deal_id = deal.id
        db.commit()

    blocked = client.delete(f"/api/portfolios/{portfolio_id}")
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "PORTFOLIO_RUN_ACTIVE"

    run_directory = artifacts_root / run_id
    artifact_path = run_directory / "output" / "cashflow.csv"
    artifact_path.parent.mkdir(parents=True)
    artifact_path.write_text("deal_id,amount\nTEST,100\n", encoding="utf-8")

    with SessionLocal() as db:
        run = db.get(CalculationRun, run_id)
        run.status = "succeeded"
        run.stage = "completed"
        db.add(CashflowEvent(
            run_id=run_id,
            deal_id=deal_id,
            business_deal_id="TEST",
            event_order=1,
            payment_date=date(2026, 12, 21),
            payment_type="principal",
            stream="credit",
            amount=Decimal("100"),
            raw_fields={},
        ))
        db.add(ValidationIssue(
            run_id=run_id,
            deal_id="TEST",
            severity="warning",
            code="TEST_WARNING",
            message="Проверка удаления",
            source="test",
        ))
        artifact = StoredArtifact(
            run_id=run_id,
            artifact_type="cashflow",
            filename=artifact_path.name,
            relative_path=str(artifact_path.relative_to(artifacts_root)),
            sha256="0" * 64,
            size_bytes=artifact_path.stat().st_size,
        )
        db.add(artifact)
        db.commit()
        artifact_id = artifact.id

    response = client.delete(f"/api/portfolios/{portfolio_id}")
    assert response.status_code == 204
    assert response.content == b""
    assert client.get(f"/api/portfolios/{portfolio_id}").status_code == 404
    assert client.get(f"/api/deals/{deal_id}").status_code == 404
    assert client.get(f"/api/runs/{run_id}").status_code == 404
    assert client.get(f"/api/artifacts/{artifact_id}/download").status_code == 404
    assert client.delete(f"/api/portfolios/{portfolio_id}").status_code == 404
    assert not run_directory.exists()

    with SessionLocal() as db:
        assert db.get(Portfolio, portfolio_id) is None
        assert db.get(PortfolioVersion, generated["result"]["version_id"]) is None
        assert db.get(Deal, deal_id) is None
        assert db.get(CalculationRun, run_id) is None


def test_curve_import_is_unit_explicit(client):
    response = client.post("/api/curves/import", json={"source": "educational_reference", "trade_date": "2026-11-21", "convention": "continuous_zero_rate_ACT365", "points": [{"bucket_code": "3m", "tenor_years": "0.25", "rate_percent": "10"}, {"bucket_code": "30y", "tenor_years": "30", "rate_percent": "12"}]})
    assert response.status_code == 201
    curve = client.get(f"/api/curves/{response.json()['id']}").json()
    assert curve["source"] == "educational_reference"
    assert curve["points"][0]["rate_decimal"] == "0.100000000000"


def test_historical_analysis_is_honestly_blocked(client):
    response = client.post("/api/analysis/historical", json={})
    assert response.status_code == 409
    assert response.json()["code"] == "HISTORICAL_SNAPSHOTS_MISSING"

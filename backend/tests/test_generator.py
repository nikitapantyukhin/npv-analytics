from datetime import date

from app.domain.generator import generate_deals, largest_remainder, validate_deal_rows
from app.schemas import GeneratorRequest


def make_config(count: int = 10, seed: int = 42) -> GeneratorRequest:
    return GeneratorRequest(name="Тест", count=count, seed=seed, valuation_date=date(2026, 11, 21))


def test_largest_remainder_is_exact():
    assert largest_remainder(7, {"credit": 70, "deposit": 30}) == {"credit": 5, "deposit": 2}


def test_generator_is_reproducible_and_contract_valid():
    first, first_stats = generate_deals(make_config(100, 17))
    second, second_stats = generate_deals(make_config(100, 17))
    assert first == second
    assert first_stats["deals_hash"] == second_stats["deals_hash"]
    assert first_stats["credit_count"] == 70
    assert first_stats["deposit_count"] == 30
    assert first_stats["schedule_counts"] == {"ANN": 50, "RGM": 30, "SIMPLE": 20}
    assert validate_deal_rows(first) == []
    assert len({row["deal_id"] for row in first}) == 100


def test_generator_supports_one_and_thousand_rows():
    for count in (1, 1000):
        deals, stats = generate_deals(make_config(count))
        assert len(deals) == count
        assert stats["count"] == count


def test_advanced_generator_parameters_reach_cashflow_contract():
    config = GeneratorRequest(
        name="Расширенный портфель",
        count=100,
        seed=2026,
        valuation_date=date(2026, 11, 21),
        credit_share=60,
        fixed_share=40,
        min_rate_percent="10",
        max_rate_percent="12",
        min_float_margin_percent="1",
        max_float_margin_percent="2",
        schedules={"ann": 20, "rgm": 30, "simple": 50},
        interest_periods={"monthly": 50, "quarterly": 30, "end_of_term": 20},
        principal_period_months=3,
        repricing_period_months=3,
        payment_day=-1,
        act365_share=25,
        max_deal_age_months=60,
        cap_floor_share=100,
        prepayment_share=100,
        subsidy_share=50,
    )

    deals, stats = generate_deals(config)

    assert stats["schedule_counts"] == {"ANN": 20, "RGM": 30, "SIMPLE": 50}
    assert stats["rate_type_counts"] == {"FIXED": 40, "FLOAT": 60}
    assert stats["interest_period_counts"] == {"1M": 50, "3M": 30, "ENDDATE": 20}
    assert stats["prepayment_count"] == 60
    assert stats["subsidy_count"] == 30
    assert stats["generator_version"] == "npv-generator/2.0.0"
    assert sum(row["day_convention_cd"] == "ACT/365" for row in deals) == 25
    assert any(row["deal_dttm"] < config.valuation_date.isoformat() for row in deals)
    assert validate_deal_rows(deals) == []

    fixed = [row for row in deals if row["rate_type_cd"] == "FIXED"]
    floating = [row for row in deals if row["rate_type_cd"] == "FLOAT"]
    assert all(0.10 <= float(row["interest_rate"]) <= 0.12 for row in fixed)
    assert all(0.01 <= float(row["interest_rate"]) <= 0.02 for row in floating)
    assert all(row["repricing_rule_period_cd"] == "3M" for row in floating)
    assert all(row["floor_limit_interest_rate"] and row["cap_limit_interest_rate"] for row in floating)
    assert all(row["regular_payment_rule_period_cd"] == "3M" for row in deals if row["discriminator"] != "SIMPLE")
    assert all(row["interest_payment_rule_day_num"] == "-1" for row in deals)
    assert all(bool(row["prepayment_schedule"]) for row in deals if float(row["current_principal_amt"]) > 0)

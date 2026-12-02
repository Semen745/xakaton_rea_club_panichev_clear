"""Additive scenario calculation for the 90-day campaign and its segments."""
from decimal import Decimal
from math import ceil


def calculate_roi_scenario(
    target_patients, avg_check_rub, conversion_pct, contact_cost_rub, avg_margin_pct,
    platform_monthly_cost_rub=25000, *, campaign_cost_fixed=None, audience_size=None, expected_checks=None,
):
    def as_decimal(value):
        return Decimal(str(value))

    n = target_patients
    audience_size = n if audience_size is None else audience_size
    fixed = as_decimal(platform_monthly_cost_rub) if campaign_cost_fixed is None else as_decimal(campaign_cost_fixed)
    share = Decimal(n) / audience_size if audience_size else Decimal(0)
    allocated = fixed * share
    checks = as_decimal(avg_check_rub) * n if expected_checks is None else as_decimal(expected_checks)
    conversion = as_decimal(conversion_pct) / 100
    margin_pct = as_decimal(avg_margin_pct) / 100
    revenue = checks * conversion
    margin = revenue * margin_pct
    variable = n * as_decimal(contact_cost_rub)
    cost = variable + allocated
    net = margin - cost
    return {
        "target_patients": n, "audience_size": audience_size,
        "avg_check_rub": float(checks / n) if n else None, "expected_returned": float(n * conversion),
        "conversion_pct": float(conversion_pct), "extra_revenue_rub": float(revenue), "extra_margin_rub": float(margin),
        "platform_90d_cost_rub": float(fixed), "fixed_cost_share": float(share), "allocated_fixed_cost_rub": float(allocated),
        "variable_cost_rub": float(variable), "campaign_cost_rub": float(cost), "net_profit_rub": float(net),
        "roi_pct": float(net / cost * 100) if cost else None,
        "payback_days": float(cost * 90 / margin) if margin > 0 else None,
        "break_even_patients": ceil(cost * n / (checks * margin_pct)) if n and checks * margin_pct > 0 else None,
    }

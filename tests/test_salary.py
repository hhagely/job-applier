"""Salary extraction (structured source data, then description text) and the
per-profile minimum-salary rule."""

from __future__ import annotations

from dataclasses import replace

import pytest

from job_applier.filters import build_config, config_for, evaluate_profile
from job_applier.filters.rules import _BUILTIN_DEFAULT
from job_applier.models.db import FilterStatus, SearchProfile
from job_applier.salary import (
    Salary,
    annualize,
    parse_salary_text,
    posting_salary,
    salary_columns,
    short_money,
    stored_salary,
    to_usd,
)
from job_applier.sources.base import RawJob

# ---- structured source data -------------------------------------------------


def test_ashby_reads_the_salary_component_not_equity():
    raw = {
        "compensation": {
            "summaryComponents": [
                {"compensationType": "EquityCashValue", "interval": "1 YEAR", "currencyCode": "USD",
                 "minValue": None, "maxValue": None},
                {"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD",
                 "minValue": 228000, "maxValue": 290000},
            ]
        }
    }
    assert posting_salary("ashby", raw, "") == Salary(228000, 290000, "USD", "year")


@pytest.mark.parametrize(
    ("interval", "period"),
    [("per-year-salary", "year"), ("per-hour-wage", "hour"), ("per-month-salary", "month")],
)
def test_lever_salary_range(interval, period):
    lo, hi = {"year": (150000, 170000), "hour": (40, 55), "month": (9000, 12000)}[period]
    raw = {"salaryRange": {"min": lo, "max": hi, "currency": "USD", "interval": interval}}
    assert posting_salary("lever", raw, "") == Salary(lo, hi, "USD", period)


def test_smartrecruiters_compensation():
    raw = {"compensation": {"min": 160000, "max": 220000, "currency": "USD", "period": "YEARLY"}}
    assert posting_salary("smartrecruiters", raw, "") == Salary(160000, 220000, "USD", "year")


def test_implausible_structured_pay_falls_back_to_the_text():
    # "$230 - $350" a year is a data-entry slip, not a salary.
    raw = {"compensation": {"summaryComponents": [
        {"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD",
         "minValue": 230, "maxValue": 350}]}}
    assert posting_salary("ashby", raw, "") is None
    assert posting_salary("ashby", raw, "Salary: $230,000 - $350,000") == Salary(
        230000, 350000, "USD", "year"
    )


def test_structured_data_wins_over_the_text():
    raw = {"salaryRange": {"min": 150000, "max": 170000, "currency": "USD", "interval": "per-year-salary"}}
    got = posting_salary("lever", raw, "Range: $90,000 - $100,000")
    assert got == Salary(150000, 170000, "USD", "year")


# ---- description text -------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Greenhouse's pay-transparency block, entity-escaped as stored.
        (
            '&lt;div class="pay-range"&gt;&lt;span&gt;$108,800&lt;/span&gt;&lt;span class="divider"&gt;'
            "&amp;mdash;&lt;/span&gt;&lt;span&gt;$160,000 USD&lt;/span&gt;&lt;/div&gt;",
            Salary(108800, 160000, "USD", "year"),
        ),
        ("The base salary range is $139,000 to $213,000.", Salary(139000, 213000, "USD", "year")),
        ("Salary range: $86,000 – $145,000", Salary(86000, 145000, "USD", "year")),
        ("Pay: $150k - $180k", Salary(150000, 180000, "USD", "year")),
        ("Pay: $150-180K", Salary(150000, 180000, "USD", "year")),
        ("USD $124,000.00 - USD $329,200.00 /Yr", Salary(124000, 329200, "USD", "year")),
        ("Hourly Rate Range $23.41 — $31.20 USD", Salary(23.41, 31.20, "USD", "hour")),
        ("Pay: $75/hr", Salary(75, 75, "USD", "hour")),
        ("Salary: £55,000 - £70,000", Salary(55000, 70000, "GBP", "year")),
        ("Salary: CA$120,000 - CA$140,000", Salary(120000, 140000, "CAD", "year")),
        ("Salary: $120,000 - $140,000 CAD", Salary(120000, 140000, "CAD", "year")),
        # Pay zones: the widest span, so no zone's top is lost.
        (
            "Zone 1: $179,400 - $224,300 Zone 2: $171,600 - $214,500 Zone 3: $156,000 - $195,000",
            Salary(156000, 224300, "USD", "year"),
        ),
        # A heading or perk right after a range a pay word introduced is still pay.
        ("Pay Range: $199,000 - $265,000 Bonus: This role is bonus eligible",
         Salary(199000, 265000, "USD", "year")),
        ("Salary range $120,000 - $140,000 USD annual bonus eligible",
         Salary(120000, 140000, "USD", "year")),
        ("Salary $150,000 - $180,000 plus bonus and equity", Salary(150000, 180000, "USD", "year")),
        # ...but a range named as a bonus right after it isn't folded in.
        ("Salary $150k-$200k, plus $10k - $20k signing bonus", Salary(150000, 200000, "USD", "year")),
        # Mixed periods are annualized into one yearly span (hourly x 2080)...
        ("Salary: $120,000 - $140,000/yr. Contractors: $70/hr", Salary(120000, 145600, "USD", "year")),
        # ...leaving out day rates, which have no safe yearly conversion.
        ("Pay rate: $500 - $600/day or $60 - $70/hr", Salary(124800, 145600, "USD", "year")),
        # A 401k mention earlier doesn't hide a salary named after it.
        ("Benefits incl. 401k. Anticipated Base Salary Range $190,600 — $263,900 USD",
         Salary(190600, 263900, "USD", "year")),
    ],
)
def test_parses_salary_text(text, expected):
    assert parse_salary_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Competitive salary and equity.",
        "We have $2.4B+ in verified purchases.",
        "We raised $20M - $30M in funding.",
        "Monthly event credits ($1,200/yr).",
        "401(k) match of $2 for every $1, up to $15,000 annually.",
        "Signing bonus of $10,000 - $20,000.",
        "We offer a $20,000 - $40,000 relocation package.",
        "Enterprise customers, typically €20k–50k ARR, with around 60 renewals.",
        "Base pay $50 - $60.",  # too small to be yearly, and no period stated
    ],
)
def test_ignores_money_that_is_not_a_salary(text):
    assert parse_salary_text(text) is None


def test_annualize():
    assert annualize(30, "hour") == 62400
    assert annualize(10000, "month") == 120000
    assert annualize(500, "day") is None
    assert annualize(None, "year") is None


# ---- the minimum-salary rule ------------------------------------------------


def _job(salary: Salary | None) -> RawJob:
    return RawJob(
        source="test",
        source_id="1",
        url="https://example.com/1",
        title="Senior Software Engineer",
        company_name="Co",
        description="TypeScript and React.",
        location="Remote - US",
        salary=salary,
    )


def _cfg(min_salary: int | None, usd_rates: dict[str, float] | None = None):
    cfg = build_config(
        role_titles=[], seniority_terms=["senior"], required_tech=["typescript"],
        excluded_tech=[], min_salary=min_salary,
    )
    return replace(cfg, usd_rates=usd_rates or {})


RATES = {"USD": 1.0, "EUR": 1.09, "GBP": 1.27}


def test_a_salary_topping_out_below_the_minimum_is_dropped():
    result = evaluate_profile(_job(Salary(100000, 120000, "USD", "year")), _cfg(150000))
    assert result.status is FilterStatus.dropped
    assert result.reason == "salary max $120k below your $150k minimum"


@pytest.mark.parametrize(
    "salary",
    [
        Salary(120000, 160000, "USD", "year"),  # range reaches the minimum
        Salary(150000, 150000, "USD", "year"),  # exactly at it
        None,  # no salary listed / unparseable
        Salary(100000, 120000, "EUR", "year"),  # another currency, no rates stored
        Salary(500, 600, "USD", "day"),  # no safe yearly conversion
        Salary(130000, None, "USD", "year"),  # no stated top
        Salary(70, 80, "USD", "hour"),  # 80 x 2080 = $166k a year
    ],
)
def test_never_drops_on_a_guess_or_an_overlap(salary):
    assert evaluate_profile(_job(salary), _cfg(150000)).status is FilterStatus.passed


def test_hourly_pay_is_annualized_before_comparing():
    result = evaluate_profile(_job(Salary(25, 30, "USD", "hour")), _cfg(150000))
    assert result.reason == "salary max $62.4k a year ($30/hour) below your $150k minimum"


@pytest.mark.parametrize(
    ("value", "expected"),
    [(150000, "$150k"), (53040, "$53k"), (42500, "$42.5k"), (999_960, "$1000k"), (30, "$30"),
     (31.2, "$31.20")],
)
def test_short_money_rounds_before_choosing_a_format(value, expected):
    assert short_money(value, "USD") == expected


def test_salary_columns_round_trip_through_stored_salary():
    from types import SimpleNamespace

    salary = Salary(25.5, 31.0, "USD", "hour")
    assert stored_salary(SimpleNamespace(**salary_columns(salary))) == salary
    assert stored_salary(SimpleNamespace(**salary_columns(None))) is None


def test_a_profile_without_criteria_still_carries_its_minimum():
    # The built-in-defaults fallback (fresh / onboarding profile) must not lose it.
    assert config_for(SearchProfile(min_salary=150000)).min_salary == 150000
    assert config_for(SearchProfile()) is _BUILTIN_DEFAULT


def test_no_minimum_keeps_everything():
    assert evaluate_profile(_job(Salary(30000, 40000, "USD", "year")), _cfg(None)).status is (
        FilterStatus.passed
    )


# ---- other currencies, converted with the stored ECB rates -----------------


def test_a_euro_salary_below_the_minimum_once_converted_is_dropped():
    result = evaluate_profile(_job(Salary(60000, 70000, "EUR", "year")), _cfg(150000, RATES))
    assert result.status is FilterStatus.dropped
    assert result.reason == "salary max €70k (~$76.3k) below your $150k minimum"


def test_a_pound_hourly_rate_is_annualized_then_converted():
    result = evaluate_profile(_job(Salary(40, 50, "GBP", "hour")), _cfg(150000, RATES))
    assert result.reason == (
        "salary max £104k a year (~$132k, £50/hour) below your $150k minimum"
    )


@pytest.mark.parametrize(
    "salary",
    [
        Salary(120000, 140000, "EUR", "year"),  # €140k = $152.6k
        Salary(100000, 120000, "GBP", "year"),  # £120k = $152.4k
        Salary(5_000_000, 9_000_000, "JPY", "year"),  # no rate for this currency
    ],
)
def test_a_converted_salary_reaching_the_minimum_or_with_no_rate_is_kept(salary):
    assert evaluate_profile(_job(salary), _cfg(150000, RATES)).status is FilterStatus.passed


def test_to_usd():
    assert to_usd(100, "USD", {}) == 100
    assert to_usd(100, "EUR", RATES) == pytest.approx(109)
    assert to_usd(100, "JPY", RATES) is None


# ---- currencies beyond USD/GBP/EUR ------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Salary: CHF 120,000 - 150,000", Salary(120000, 150000, "CHF", "year")),
        ("Base salary EUR 70k - 80k", Salary(70000, 80000, "EUR", "year")),
        ("Compensation: ₹3,000,000 - ₹4,500,000", Salary(3_000_000, 4_500_000, "INR", "year")),
        ("Salary range ₩80,000,000 - ₩100,000,000", Salary(80_000_000, 100_000_000, "KRW", "year")),
        ("Salary: ¥9,000,000 - ¥12,000,000 JPY", Salary(9_000_000, 12_000_000, "JPY", "year")),
        ("Salary: CNY ¥500,000 - ¥700,000", Salary(500_000, 700_000, "CNY", "year")),
        ("Pay: R$ 180,000 - R$ 240,000", Salary(180_000, 240_000, "BRL", "year")),
        ("Salary: NZ$140,000 - NZ$160,000", Salary(140_000, 160_000, "NZD", "year")),
        ("Pay: SEK 55,000 per month", Salary(55_000, 55_000, "SEK", "month")),
    ],
)
def test_reads_other_currencies_by_code_or_symbol(text, expected):
    assert parse_salary_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Salary: ¥9,000,000 - ¥12,000,000",  # yen or yuan: not guessed
        "Experience with PHP 7 - 8 required",  # the language, not the peso
        "Salary: $9,000,000 - $12,000,000",  # a dollar figure that size isn't pay
    ],
)
def test_ambiguous_or_implausible_figures_are_not_read(text):
    assert parse_salary_text(text) is None


def test_structured_pay_in_a_small_unit_currency_is_plausible():
    raw = {"salaryRange": {"min": 9_000_000, "max": 12_000_000, "currency": "JPY",
                           "interval": "per-year-salary"}}
    assert posting_salary("lever", raw, "") == Salary(9_000_000, 12_000_000, "JPY", "year")


def test_a_yen_salary_is_converted_and_shown_in_millions():
    result = evaluate_profile(
        _job(Salary(9_000_000, 12_000_000, "JPY", "year")), _cfg(150000, {"JPY": 0.0066})
    )
    assert result.reason == "salary max JPY 12M (~$79.2k) below your $150k minimum"


def test_short_money_shortens_millions():
    # Halves round up, matching the frontend's formatAmount.
    assert short_money(1_250_000, "INR") == "₹1.3M"
    assert short_money(1_200_000, "INR") == "₹1.2M"
    assert short_money(12_000_000, "JPY") == "JPY 12M"


def test_a_us_band_wins_over_a_band_in_another_currency_listed_first():
    text = (
        "In the UK, the base compensation range is GBP 81,000 - GBP 97,000. "
        "In the US, the base compensation range is $123,933 - $148,719."
    )
    assert parse_salary_text(text) == Salary(123933, 148719, "USD", "year")


def test_a_code_before_the_symbol_names_the_currency():
    text = "Estimated annual salary is between CAD $109,000 - $150,000."
    assert parse_salary_text(text) == Salary(109000, 150000, "CAD", "year")


# ---- European grouping, currency after the figure, lakhs ---------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Gehalt: 60.000 € - 75.000 € pro Jahr", Salary(60000, 75000, "EUR", "year")),
        ("Salary: €70.000 - €80.000", Salary(70000, 80000, "EUR", "year")),
        ("Salary range: 55 000 - 65 000 EUR", Salary(55000, 65000, "EUR", "year")),
        ("Salary: 1.342.000 - 1.846.000 SEK", Salary(1_342_000, 1_846_000, "SEK", "year")),
        ("Salary: 45 000 SEK per month", Salary(45000, 45000, "SEK", "month")),
        ("Salary: 120,000 - 150,000 CHF", Salary(120000, 150000, "CHF", "year")),
        ("Rate: 28,61 € per hour", Salary(28.61, 28.61, "EUR", "hour")),
        ("Salary: 70.000,50 € - 80.000,00 € annually", Salary(70000.5, 80000, "EUR", "year")),
        ("CTC: ₹25,00,000 - ₹30,00,000", Salary(2_500_000, 3_000_000, "INR", "year")),
        ("Salary: 25 - 30 LPA", Salary(2_500_000, 3_000_000, "INR", "year")),
        ("CTC: 28 LPA", Salary(2_800_000, 2_800_000, "INR", "year")),
        ("Compensation: ₹25 - 30 lakhs per annum", Salary(2_500_000, 3_000_000, "INR", "year")),
        ("Salary: Rs. 1.2 - 1.5 crore", Salary(12_000_000, 15_000_000, "INR", "year")),
        ("Stipend-free role. Salary: ₹1.5 lakh per month", Salary(150_000, 150_000, "INR", "month")),
    ],
)
def test_reads_european_grouping_trailing_currencies_and_lakhs(text, expected):
    assert parse_salary_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Salaire : 120 000 $ - 150 000 $",  # trailing $: usually Canadian, not guessed
        "Salary: 45 000 - 55 000 kr per month",  # kr: SEK, NOK, or DKK
        "Teams of 50 - 100 people, founded 2015 - 2020",  # no currency at all
        "We have 2 lakh users",  # a lone lakh figure with no pay word
        "Our app serves 1-2 crore users across India.",  # a bare lakh range is a count
        "We have 10 - 20 lakh customers.",
        "Relocation: 5.000 € relocation package",  # a benefit, not pay
    ],
)
def test_figures_with_an_unclear_or_no_currency_are_not_read(text):
    assert parse_salary_text(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Salary: €60.000 - €75.000. Our platform reaches 10 - 20 lakh learners.",
            Salary(60000, 75000, "EUR", "year"),
        ),
        (
            "Salary: £70,000 - £90,000. We serve 1-2 crore customers.",
            Salary(70000, 90000, "GBP", "year"),
        ),
        # The trailing-currency range is stated first, so it names the currency.
        ("Salary: 60.000 € - 75.000 €, or £50,000 - £65,000 in London", Salary(60000, 75000, "EUR", "year")),
    ],
)
def test_the_currency_stated_first_in_the_text_wins(text, expected):
    assert parse_salary_text(text) == expected


def test_us_formatting_is_unchanged_by_the_new_groupings():
    assert parse_salary_text("Salary: $150,000.00 - $180,000.50") == Salary(150000, 180000.5, "USD", "year")
    assert parse_salary_text("Pay: $31.20/hr") == Salary(31.2, 31.2, "USD", "hour")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Salary: $170,000-$220,0000", Salary(170000, 220000, "USD", "year")),  # extra zero
        ("Pay range: $75,700 - $97.000", Salary(75700, 97000, "USD", "year")),  # dot for comma
        ("The pay range is $100,00 - $140,000 USD per year", Salary(140000, 140000, "USD", "year")),
    ],
)
def test_typos_in_us_figures_read_as_before(text, expected):
    assert parse_salary_text(text) == expected

"""Jurisdiction and eligibility rules.

These rules decide how an instrument is labelled and what the interface tells the user. They never enable
anything: real-money trading is off everywhere in this build, whatever a rule says. They are a reading of
public regulator pages on the date shown, not legal advice. A jurisdiction without loaded rules is reported
as not assessed rather than assumed to be allowed.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from services.markets.instruments import Instrument, MarketCategory, SupportState


class Eligibility(StrEnum):
    PERMITTED_VIA_REGISTERED_INTERMEDIARY = "permitted_via_registered_intermediary"
    PERMITTED_WITH_CONDITIONS = "permitted_with_conditions"
    NOT_PERMITTED = "not_permitted"
    NOT_ASSESSED = "not_assessed"


REVIEWED_ON = "2026-12-28"


@dataclass(frozen=True)
class RuleSource:
    title: str
    url: str


_RBI_FAQ = RuleSource("RBI FAQ on forex transactions", "https://rbi.org.in/Scripts/FAQView.aspx?Id=146")
_LRS = RuleSource(
    "RBI Master Direction on the Liberalised Remittance Scheme",
    "https://rbi.org.in/Scripts/BS_ViewMasDirections.aspx?id=10192",
)
_SEBI_ALGO = RuleSource(
    "SEBI circular of 4 February 2025 on retail algorithmic trading",
    "https://taxguru.in/sebi/sebi-circular-safer-participation-retail-investors-algorithmic-trading.html",
)
_SEBI_OPINION = RuleSource(
    "SEBI caution of 30 April 2025 on opinion trading",
    "https://newsonair.gov.in/sebi-warns-investors-against-opinion-trading-platforms",
)
_FIU = RuleSource(
    "FIU-IND action on unregistered virtual asset providers",
    "https://newsonair.gov.in/fiu-ind-cracks-down-on-15-vda-service-providers-over-pmla-non-compliance/",
)


@dataclass(frozen=True)
class EligibilityRule:
    eligibility: Eligibility
    summary: str
    conditions: tuple[str, ...] = ()
    sources: tuple[RuleSource, ...] = ()


_ALGO_CONDITIONS = (
    "Use a SEBI-registered broker; orders sent through an API need that broker's client-specific key, "
    "a whitelisted static IP, and two-factor login.",
    "Algorithmic orders carry an exchange-issued identifier, and strategies above the order-rate threshold "
    "must be registered through the broker.",
)
_LRS_CONDITIONS = (
    "Remittances fall under the Liberalised Remittance Scheme limit of USD 250,000 per person per financial year.",
    "Money cannot be remitted for margin or margin calls to an overseas exchange or counterparty.",
)

_INDIA: dict[MarketCategory, EligibilityRule] = {
    MarketCategory.INDIAN_EQUITIES: EligibilityRule(
        Eligibility.PERMITTED_VIA_REGISTERED_INTERMEDIARY,
        "Indian shares can be traded through a SEBI-registered broker.",
        _ALGO_CONDITIONS,
        (_SEBI_ALGO,),
    ),
    MarketCategory.INDICES: EligibilityRule(
        Eligibility.PERMITTED_VIA_REGISTERED_INTERMEDIARY,
        "An index itself cannot be bought; index derivatives on Indian exchanges need a registered broker.",
        _ALGO_CONDITIONS,
        (_SEBI_ALGO,),
    ),
    MarketCategory.GLOBAL_EQUITIES: EligibilityRule(
        Eligibility.PERMITTED_WITH_CONDITIONS,
        "Residents can buy listed overseas shares with their own remitted money.",
        _LRS_CONDITIONS,
        (_LRS,),
    ),
    MarketCategory.INTERNATIONAL_EQUITIES: EligibilityRule(
        Eligibility.PERMITTED_WITH_CONDITIONS,
        "Residents can buy listed overseas shares with their own remitted money.",
        _LRS_CONDITIONS,
        (_LRS,),
    ),
    MarketCategory.FOREIGN_EXCHANGE: EligibilityRule(
        Eligibility.PERMITTED_WITH_CONDITIONS,
        "Residents may deal only with authorised persons, on RBI-authorised platforms, or on NSE, BSE, and MSE.",
        (
            "Rupee currency derivatives are allowed only to hedge a contracted exposure.",
            "Offshore retail forex platforms are not authorised, and RBI's Alert List of them is not exhaustive.",
            "Remitting margin for online forex trading is not allowed.",
        ),
        (_RBI_FAQ, _LRS),
    ),
    MarketCategory.COMMODITIES: EligibilityRule(
        Eligibility.PERMITTED_WITH_CONDITIONS,
        "Commodity derivatives on Indian exchanges need a registered broker; margin cannot be sent overseas.",
        (*_ALGO_CONDITIONS, _LRS_CONDITIONS[1]),
        (_SEBI_ALGO, _LRS),
    ),
    MarketCategory.ENERGY: EligibilityRule(
        Eligibility.PERMITTED_WITH_CONDITIONS,
        "Energy derivatives on Indian exchanges need a registered broker; margin cannot be sent overseas.",
        (*_ALGO_CONDITIONS, _LRS_CONDITIONS[1]),
        (_SEBI_ALGO, _LRS),
    ),
    MarketCategory.FUTURES: EligibilityRule(
        Eligibility.PERMITTED_WITH_CONDITIONS,
        "Exchange-traded futures in India need a registered broker. Overseas futures need margin remittances, "
        "which are not allowed.",
        (*_ALGO_CONDITIONS, _LRS_CONDITIONS[1]),
        (_SEBI_ALGO, _LRS),
    ),
    MarketCategory.OPTIONS: EligibilityRule(
        Eligibility.PERMITTED_WITH_CONDITIONS,
        "Exchange-traded options in India need a registered broker. Writing overseas options needs margin "
        "remittances, which are not allowed.",
        (*_ALGO_CONDITIONS, _LRS_CONDITIONS[1]),
        (_SEBI_ALGO, _LRS),
    ),
    MarketCategory.CRYPTOCURRENCIES: EligibilityRule(
        Eligibility.PERMITTED_WITH_CONDITIONS,
        "Virtual asset providers serving India must be registered with FIU-IND. Tax rules for virtual assets apply.",
        (
            "Check that the platform is on FIU-IND's current list before using it.",
            "Take tax advice; this project does not calculate tax.",
        ),
        (_FIU,),
    ),
    MarketCategory.PREDICTION_MARKETS: EligibilityRule(
        Eligibility.NOT_PERMITTED,
        "SEBI has warned that opinion-trading platforms are outside its protection and that dealing in "
        "securities on them is illegal. The platform treats this category as unsupported.",
        (),
        (_SEBI_OPINION,),
    ),
}


def assess(instrument: Instrument, jurisdiction: str) -> dict[str, Any]:
    """Eligibility of an instrument for a user in ``jurisdiction``, with the reasons and sources."""
    region = jurisdiction.upper()
    rule: EligibilityRule | None = _INDIA.get(instrument.category) if region == "IN" else None
    # A dollar-priced metal or energy quote is an overseas product whatever its category.
    if (
        region == "IN"
        and rule is not None
        and instrument.category in (MarketCategory.FUTURES, MarketCategory.OPTIONS)
        and instrument.quote_currency != "INR"
    ):
        rule = EligibilityRule(
            Eligibility.NOT_PERMITTED,
            "Overseas derivatives need margin remittances, which the Liberalised Remittance Scheme does not allow.",
            (),
            (_LRS,),
        )
    if rule is None:
        rule = EligibilityRule(
            Eligibility.NOT_ASSESSED,
            f"No rules are loaded for {instrument.category.value.replace('_', ' ')} in jurisdiction '{region}'.",
        )
    return {
        "symbol": instrument.symbol,
        "category": instrument.category.value,
        "jurisdiction": region,
        "eligibility": rule.eligibility.value,
        "summary": rule.summary,
        "conditions": list(rule.conditions),
        "sources": [{"title": s.title, "url": s.url} for s in rule.sources],
        "platform_support": effective_support(instrument, region).value,
        "real_money_trading_enabled": False,
        "reviewed_on": REVIEWED_ON,
        "disclaimer": "General information read from public pages on the review date. Not legal or tax advice.",
    }


def effective_support(instrument: Instrument, jurisdiction: str) -> SupportState:
    """Support after jurisdiction rules. A rule can only reduce support, never raise it.

    Paper trading of a product that is not permitted stays available as research only, so a user is not
    encouraged to practise trades they may not place.
    """
    if jurisdiction.upper() != "IN":
        return instrument.support
    rule = _INDIA.get(instrument.category)
    blocked = rule is not None and rule.eligibility is Eligibility.NOT_PERMITTED
    if blocked and instrument.support is SupportState.PAPER:
        return SupportState.RESEARCH_ONLY
    return instrument.support

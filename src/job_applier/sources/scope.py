"""Country scoping of boards: which stored boards a scrape should fetch.

A board tagged with countries (``SourceSlug.countries``) is fetched only while
some profile searches one of them; the US is always searched.
"""

from __future__ import annotations

from sqlmodel import Session, select

from job_applier.countries import US, markets_from_rows
from job_applier.models import SearchProfile, SourceSlug

def searched_countries(session: Session) -> set[str]:
    """Every country a profile on this install searches, the US always among them."""
    searched = {US}
    for rows in session.exec(select(SearchProfile.markets)):
        searched.update(market.country for market in markets_from_rows(rows))
    return searched


def board_is_searched(row: SourceSlug, searched: set[str]) -> bool:
    """Whether a scrape should fetch this board, given ``searched_countries``.

    Fetching costs network time and a request against the ATS's rate limit, so a
    board only one country's searchers want waits until someone searches it.
    """
    return not row.countries or not searched.isdisjoint(row.countries)

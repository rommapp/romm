from typing import TypedDict


class IfdbIdentification(TypedDict, total=False):
    ifids: list[str]
    format: str


class IfdbBibliographic(TypedDict, total=False):
    title: str
    author: str
    language: str
    # A year, or a full date.
    firstpublished: str
    genre: str
    # Formatted as HTML.
    description: str
    series: str
    seriesnumber: str


class IfdbCoverArt(TypedDict, total=False):
    url: str


class IfdbListing(TypedDict, total=False):
    # The listing's permanent ID.
    tuid: str
    link: str
    coverart: IfdbCoverArt
    # The mean of the members' 1-5 star ratings.
    averageRating: float
    ratingCountAvg: int


class IfdbGame(TypedDict, total=False):
    """A game as `viewgame?json` returns it."""

    identification: IfdbIdentification
    bibliographic: IfdbBibliographic
    ifdb: IfdbListing


class IfdbSearchResult(TypedDict, total=False):
    tuid: str
    title: str
    author: str
    link: str
    coverArtLink: str


class IfdbSearchResponse(TypedDict, total=False):
    games: list[IfdbSearchResult]

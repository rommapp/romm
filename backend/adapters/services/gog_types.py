from typing import NotRequired, TypedDict


class GogCatalogTag(TypedDict):
    name: str
    slug: str


class GogCatalogProduct(TypedDict):
    # The catalog sends product IDs as strings; the v2 API sends numbers.
    id: str
    slug: str
    title: str
    productType: str
    coverVertical: NotRequired[str]
    coverHorizontal: NotRequired[str]
    releaseDate: NotRequired[str | None]
    developers: NotRequired[list[str]]
    publishers: NotRequired[list[str]]
    genres: NotRequired[list[GogCatalogTag]]
    operatingSystems: NotRequired[list[str]]
    storeLink: NotRequired[str]


class GogCatalogResponse(TypedDict):
    productCount: int
    products: list[GogCatalogProduct]


class GogLink(TypedDict):
    href: str


class GogTemplatedLink(TypedDict):
    # `{formatter}` in the URL selects a size; the URL without it serves the original.
    href: str
    templated: NotRequired[bool]
    formatters: NotRequired[list[str]]


class GogProductLinks(TypedDict):
    image: NotRequired[GogTemplatedLink]


class GogProduct(TypedDict):
    id: int
    title: str
    globalReleaseDate: NotRequired[str | None]
    # False for goodies such as soundtracks and artbooks.
    isInstallable: NotRequired[bool | None]
    _links: NotRequired[GogProductLinks]


class GogCompany(TypedDict):
    name: str


class GogTag(TypedDict):
    id: int
    name: str
    slug: str


class GogFeature(TypedDict):
    id: str
    name: str


class GogSeries(TypedDict):
    id: int
    name: str


class GogEsrbCategory(TypedDict):
    id: int
    name: str


class GogEsrbRating(TypedDict):
    category: GogEsrbCategory


class GogAgeBoardRating(TypedDict):
    ageRating: int


class GogLanguage(TypedDict):
    code: str
    name: str


class GogLocalizationScope(TypedDict):
    # Either "text" or "audio".
    type: str


class GogLocalizationDetails(TypedDict):
    language: GogLanguage
    localizationScope: GogLocalizationScope


class GogLocalization(TypedDict):
    _embedded: GogLocalizationDetails


class GogScreenshotLinks(TypedDict):
    self: GogTemplatedLink


class GogScreenshot(TypedDict):
    _links: GogScreenshotLinks


class GogVideo(TypedDict):
    # "youtube" for every video seen so far.
    provider: str
    videoId: str


class GogGameEmbedded(TypedDict):
    product: GogProduct
    # One of "GAME", "PACK" or "DLC".
    productType: str
    developers: NotRequired[list[GogCompany]]
    publisher: NotRequired[GogCompany]
    tags: NotRequired[list[GogTag]]
    features: NotRequired[list[GogFeature]]
    series: NotRequired[GogSeries | None]
    esrbRating: NotRequired[GogEsrbRating | None]
    pegiRating: NotRequired[GogAgeBoardRating | None]
    uskRating: NotRequired[GogAgeBoardRating | None]
    localizations: NotRequired[list[GogLocalization]]
    screenshots: NotRequired[list[GogScreenshot]]
    videos: NotRequired[list[GogVideo]]


class GogGameLinks(TypedDict):
    store: NotRequired[GogLink]
    boxArtImage: NotRequired[GogLink]
    # A transparent PNG with wide margins.
    logo: NotRequired[GogLink]
    # The DLCs that need this product.
    isRequiredByGames: NotRequired[list[GogLink]]


class GogGame(TypedDict):
    description: NotRequired[str]
    _links: GogGameLinks
    _embedded: GogGameEmbedded


# A gamesdb text field, keyed by locale with "*" as the default.
GogGamesdbText = TypedDict("GogGamesdbText", {"*": str}, total=False)


class GogGamesdbGame(TypedDict):
    summary: NotRequired[GogGamesdbText | None]
    # A 0-100 critic score.
    aggregated_rating: NotRequired[float | None]


class GogGamesdbReleaseRef(TypedDict):
    # "gog" for a GOG store product, whose ID is then `external_id`.
    platform_id: str
    external_id: str


class GogGamesdbRelease(TypedDict):
    """A store release in GOG Galaxy's game database."""

    summary: NotRequired[GogGamesdbText | None]
    game: NotRequired[GogGamesdbGame]
    # Content DLCs only: soundtracks, artbooks and tools are left out.
    dlcs: NotRequired[list[GogGamesdbReleaseRef]]

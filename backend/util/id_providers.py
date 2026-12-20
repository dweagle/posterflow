"""The catalogs a title's ids come from. Every other list of them reads these."""

ID_PROVIDERS = ("tmdb", "tvdb", "imdb")
# The field a record keeps each provider's id in
ID_FIELDS = tuple(f"{provider}_id" for provider in ID_PROVIDERS)
# Providers whose ids are plain numbers. An IMDb id is "tt" and a number
NUMERIC_ID_PROVIDERS = ("tmdb", "tvdb")
# The catalogs a show's season list is read from
SEASON_PROVIDERS = ("tmdb", "tvdb")
# The providers as a choice inside a pattern, as in the id tag {tmdb-123}
ID_PROVIDER_PATTERN = "|".join(ID_PROVIDERS)

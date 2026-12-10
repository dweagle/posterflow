// The catalogs a title's ids come from. A backend test keeps this equal to the backend list.
export const ID_PROVIDERS = ['tmdb', 'tvdb', 'imdb'] as const
// The field a record keeps each provider's id in
export const ID_FIELDS = ID_PROVIDERS.map((provider) => `${provider}_id` as const)
// The providers as a choice inside a pattern, as in the id tag {tmdb-123}
export const ID_PROVIDER_PATTERN = ID_PROVIDERS.join('|')

// The poster styles a maker draws in. A backend test keeps this equal to the backend list.
export const POSTER_STYLES = ['CL2K', 'MM2K'] as const
export type PosterStyle = (typeof POSTER_STYLES)[number]
// A drive has one of them, or is the user's own
export const DRIVE_STYLES = [...POSTER_STYLES, 'Custom'] as const
export type DriveStyle = (typeof DRIVE_STYLES)[number]
// The same styles as the lower-case keys of counts and filters
export type PosterStyleKey = Lowercase<PosterStyle>
export type DriveStyleKey = Lowercase<DriveStyle>

export const isPosterStyle = (value: unknown): value is PosterStyle => (POSTER_STYLES as readonly unknown[]).includes(value)
export const styleKey = <S extends DriveStyle>(style: S) => style.toLowerCase() as Lowercase<S>
// The tag a community request carries for a style
export const styleTag = (style: PosterStyle): string => `${style} Style`

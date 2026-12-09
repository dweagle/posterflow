"""Where artwork is browsed from. Every other list of sources reads these."""

# Sources a gallery can list
BROWSE_SOURCES = ("tmdb", "tvdb", "fanart", "apple")
# A chosen image can also be Plex's Gracenote square art
CANDIDATE_SOURCES = (*BROWSE_SOURCES, "gracenote")
# Sources that carry a still per episode
CARD_SOURCES = ("tmdb", "tvdb")
# Sources with square art of their own
SQUAREART_SOURCES = ("fanart", "apple")

"""The poster styles, and the styles a drive can have. Every other list of them reads these."""

# The styles a maker draws in. A preset drive, a community request and a template each have one
POSTER_STYLES = ("CL2K", "MM2K")
# What a user's own drive goes by wherever drives are grouped by style
CUSTOM_STYLE = "Custom"
DRIVE_STYLES = (*POSTER_STYLES, CUSTOM_STYLE)


def style_tag(style: str) -> str:
    """The tag a community request carries for a style."""
    return f"{style} Style"

from sqlalchemy import Column, Integer, String

from database import Base


class PosterBorder(Base):
    """What the border pass gave a placed poster: the holiday or border rule its border came
    from, and the shape of a border with rounded corners. No row = neither."""

    __tablename__ = "poster_borders"

    file_path = Column(String, primary_key=True)  # the poster in the destination folder
    border = Column(String, nullable=False)  # "holiday:<name>" or "rule:<name>"; "" = neither
    # A border with rounded corners, px on the 1000 px wide poster; 0 and 0 = none
    band_width = Column(Integer, nullable=False, default=0, server_default="0")
    inner_radius = Column(Integer, nullable=False, default=0, server_default="0")  # the art's corners inside the band

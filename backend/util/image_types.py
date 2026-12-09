"""Which image file types the app takes. Every other list of them reads these."""

# What the poster scan, the borders and the match report read
POSTER_EXTENSIONS = (".jpg", ".jpeg", ".png")
# What the sync, the uploads and the pickers take
IMAGE_EXTENSIONS = (*POSTER_EXTENSIONS, ".webp")
# What a drive sync and IDarr bring in: images and their Photoshop files
SOURCE_EXTENSIONS = (*IMAGE_EXTENSIONS, ".psd")

IMAGE_CONTENT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

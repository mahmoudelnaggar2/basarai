import io

from PIL import Image

PREVIEW_MAX_PIXELS = 512


def resize_to_preset(
    image_bytes: bytes, target_width: int, target_height: int
) -> bytes:
    image = Image.open(io.BytesIO(image_bytes))
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if "A" in image.mode else "RGB")

    img_w, img_h = image.size
    scale = max(target_width / img_w, target_height / img_h)
    new_w = int(round(img_w * scale))
    new_h = int(round(img_h * scale))
    image = image.resize((new_w, new_h), Image.Resampling.LANCZOS)

    left = (new_w - target_width) // 2
    top = (new_h - target_height) // 2
    image = image.crop((left, top, left + target_width, top + target_height))

    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def make_preview(image_bytes: bytes) -> bytes:
    """A small JPEG of the image, for an Agent to look at."""
    image = Image.open(io.BytesIO(image_bytes))
    image.thumbnail((PREVIEW_MAX_PIXELS, PREVIEW_MAX_PIXELS))
    if image.has_transparency_data:
        # JPEG has no transparency, and would turn it black.
        image = image.convert("RGBA")
        background = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(background, image)

    out = io.BytesIO()
    image.convert("RGB").save(out, format="JPEG", quality=80)
    return out.getvalue()

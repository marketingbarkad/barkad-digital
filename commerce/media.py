from io import BytesIO

from PIL import Image, ImageOps

from django.http import HttpResponse
from django.urls import reverse

from .content import public_queryset, require_permission
from .contracts import Problem, bad_input, missing, text_field
from .models import ContentImage, Product


MAX_INPUT = 3 * 1024 * 1024
MAX_PIXELS = 12_000_000
FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def upload(user, data, file):
    require_permission(user, "change")
    alt = text_field(data, "alt", 160)
    if file is None or not 0 < file.size <= MAX_INPUT:
        raise bad_input("file")
    if file.content_type not in FORMATS.values():
        raise bad_input("file")
    try:
        with Image.open(file) as image:
            if (FORMATS.get(image.format) != file.content_type or image.width * image.height > MAX_PIXELS
                    or getattr(image, "n_frames", 1) != 1):
                raise bad_input("file")
            prepared = ImageOps.exif_transpose(image)
            prepared.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            mode = "RGBA" if "A" in prepared.getbands() or "transparency" in prepared.info else "RGB"
            resized = prepared.convert(mode)
            clean = Image.new(mode, resized.size)
            clean.paste(resized)
            output = BytesIO()
            clean.save(output, format="PNG")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise bad_input("file") from None
    body = output.getvalue()
    if len(body) > 3 * 1024 * 1024:
        raise Problem("image_too_large", "Уменьшите размер изображения.", 413)
    row = ContentImage.objects.create(
        alt=alt, body=body, width=clean.width, height=clean.height, uploaded_by=user,
    )
    return describe(row)


def describe(row):
    return {"id": str(row.pk), "alt": row.alt, "url": reverse("content_image", args=(row.pk,)),
            "width": row.width, "height": row.height}


def image_response(image_id, *, preview_user=None):
    if preview_user is not None:
        require_permission(preview_user, "change")
    elif not (Product.objects.filter(image_id=image_id, active=True).exists()
              or any(public_queryset(channel).filter(image_id=image_id).exists() for channel in ("web", "mobile"))):
        raise missing()
    row = ContentImage.objects.filter(pk=image_id).only("body").first()
    if row is None:
        raise missing()
    response = HttpResponse(bytes(row.body), content_type="image/png")
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    return response

from io import BytesIO

from PIL import Image, ImageOps

from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse
from django.urls import reverse

from .content import public_queryset, require_permission
from .contracts import Problem, bad_input, forbidden, missing, text_field
from .models import ContentImage, ContentPage, ContentRevision, Product


MAX_INPUT = 3 * 1024 * 1024
MAX_PIXELS = 12_000_000
FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def upload(user, data, file):
    require_permission(user, "change")
    alt = text_field(data, "alt", 160)
    body, width, height = normalize_image(file)
    row = ContentImage.objects.create(
        alt=alt, body=body, width=width, height=height, uploaded_by=user,
    )
    return describe(row)


def normalize_image(file, *, allow_octet_stream=False):
    if file is None or not 0 < file.size <= MAX_INPUT:
        raise bad_input("file")
    generic = allow_octet_stream and file.content_type == "application/octet-stream"
    if not generic and file.content_type not in FORMATS.values():
        raise bad_input("file")
    try:
        with Image.open(file) as image:
            detected = FORMATS.get(image.format)
            if (detected is None or (not generic and detected != file.content_type)
                    or image.width * image.height > MAX_PIXELS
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
    if len(body) > MAX_INPUT:
        raise Problem("image_too_large", "Уменьшите размер изображения.", 413)
    return body, clean.width, clean.height


def remove(user, image_id):
    require_permission(user, "change")
    if not user.has_perm("commerce.delete_contentimage"):
        raise forbidden()
    try:
        with transaction.atomic():
            row = ContentImage.objects.select_for_update().filter(pk=image_id).first()
            if row is None:
                raise missing()
            row.delete()
    except ProtectedError as exc:
        labels = set()
        for obj in exc.protected_objects:
            if isinstance(obj, Product):
                labels.add(f"Товар {obj.name} ({obj.sku})")
            elif isinstance(obj, ContentPage):
                labels.add(f"Черновик {obj.title}")
            elif isinstance(obj, ContentRevision):
                labels.add(f"История публикации «{obj.title}», версия {obj.version}")
        raise Problem("image_in_use", "Изображение связано с товарами или контентом.", 409,
                      dependencies=sorted(labels)[:30]) from None
    except IntegrityError:
        raise Problem("image_in_use", "Изображение связано с товарами или контентом.", 409) from None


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

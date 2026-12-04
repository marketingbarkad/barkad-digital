from io import BytesIO
from pathlib import PurePath

from PIL import Image, ImageOps

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Prefetch
from django.db.models.deletion import ProtectedError
from django.db.models.functions import Length
from django.http import HttpResponse
from django.urls import reverse
from django.utils.http import content_disposition_header

from .content import can_view_partner_offers, partner_offers, public_queryset, require_permission, visible_banners
from .contracts import Problem, bad_input, forbidden, identity, missing, text_field
from .models import ContentImage, ContentImageFile, ContentPage, ContentRevision, MediaFolder, MediaTag, Product


MAX_BATCH_FILES = 10
MAX_INPUT_MIB = 3
MAX_INPUT = MAX_INPUT_MIB * 1024 * 1024
MAX_PIXELS = 12_000_000
RENDITION_SIZES = {ContentImageFile.Kind.THUMBNAIL: 320, ContentImageFile.Kind.CATALOG: 640}
FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def find_folder(value):
    folder = MediaFolder.objects.filter(pk=identity(value)).first()
    if folder is None:
        raise missing()
    return folder


def create_folder(user, data):
    require_permission(user, "change")
    name = text_field(data, "name", 80)
    _, created = MediaFolder.objects.get_or_create(name_key=name.casefold(), defaults={"name": name})
    if not created:
        raise Problem("folder_exists", "Папка с таким названием уже есть.", 409)


def move_image(user, data):
    require_permission(user, "change")
    folder = find_folder(data["folder_id"]) if data.get("folder_id") else None
    if not ContentImage.objects.filter(pk=identity(data.get("asset_id"))).update(folder=folder):
        raise missing()


@transaction.atomic
def edit_image(user, data):
    require_permission(user, "change")
    alt = text_field(data, "alt", 160)
    raw_tags = text_field(data, "tags", 520, required=False)
    names = {}
    for value in raw_tags.split(","):
        name = value.strip()
        if len(name) > 40:
            raise Problem("bad_input", "Длина тега не должна превышать 40 символов.", 400)
        if name:
            names.setdefault(name.casefold(), name)
    if len(names) > 10:
        raise Problem("bad_input", "Добавьте не больше 10 тегов на изображение.", 400)

    image = ContentImage.objects.select_for_update().only("alt").filter(pk=identity(data.get("asset_id"))).first()
    if image is None:
        raise missing()
    tags = []
    for key in sorted(names):
        tag, _ = MediaTag.objects.get_or_create(name_key=key, defaults={"name": names[key]})
        tags.append(tag)
    image.alt = alt
    image.save(update_fields=("alt",))
    image.tags.set(tags)


def upload(user, data, file):
    require_permission(user, "change")
    alt = text_field(data, "alt", 160)
    folder = find_folder(data["folder_id"]) if data.get("folder_id") else None
    return describe(store_image(user, folder, alt, file))


def upload_batch(user, data, files):
    require_permission(user, "change")
    if not 1 <= len(files) <= MAX_BATCH_FILES:
        raise Problem("invalid_input", f"За один раз можно загрузить от 1 до {MAX_BATCH_FILES} изображений.")
    folder = find_folder(data["folder_id"]) if data.get("folder_id") else None
    results = []
    for file in files:
        error = None
        if not 0 < file.size <= MAX_INPUT:
            error = f"пустой файл или размер превышает {MAX_INPUT_MIB} МиБ"
        elif file.content_type not in FORMATS.values():
            error = "поддерживаются изображения PNG, JPEG и WebP"
        else:
            alt = PurePath(file.name).stem.strip()[:160] or "Изображение"
            try:
                store_image(user, folder, alt, file)
            except Problem as problem:
                if problem.code == "image_too_large":
                    error = str(problem)
                else:
                    error = "файл повреждён или параметры изображения не поддерживаются"
        results.append((file.name, error))
    return folder, results


@transaction.atomic
def store_image(user, folder, alt, file):
    prepared = prepare_image(file)
    image = ContentImage.objects.create(
        alt=alt, body=encode_png(prepared), width=prepared.width, height=prepared.height,
        uploaded_by=user, folder=folder,
    )
    file.seek(0)
    files = [ContentImageFile(image=image, kind=ContentImageFile.Kind.ORIGINAL, filename=file.name, body=file.read())]
    for kind, maximum in RENDITION_SIZES.items():
        if max(prepared.size) > maximum:
            rendition = prepared.copy()
            rendition.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
            files.append(ContentImageFile(image=image, kind=kind, body=encode_png(rendition)))
    ContentImageFile.objects.bulk_create(files)
    return image


def normalize_image(file, *, allow_octet_stream=False):
    prepared = prepare_image(file, allow_octet_stream=allow_octet_stream)
    return encode_png(prepared), prepared.width, prepared.height


def prepare_image(file, *, allow_octet_stream=False):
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
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise bad_input("file") from None
    return clean


def encode_png(image):
    output = BytesIO()
    image.save(output, format="PNG")
    body = output.getvalue()
    if len(body) > MAX_INPUT:
        raise Problem("image_too_large", "Уменьшите размер изображения.", 413)
    return body


def usage_labels(references):
    labels = set()
    for reference in references:
        if isinstance(reference, Product):
            labels.add(f"Товар {reference.name} ({reference.sku})")
        elif isinstance(reference, ContentPage):
            labels.add(f"Черновик {reference.title}")
        elif isinstance(reference, ContentRevision):
            labels.add(f"История публикации «{reference.title}», версия {reference.version}")
    return sorted(labels)


def library_rows(images, usage):
    limit = 30
    products = Product.objects.only("image_id", "name", "sku")
    drafts = ContentPage.objects.only("image_id", "title")
    revisions = ContentRevision.objects.only("image_id", "title", "version")
    if usage in {"used", "unused"}:
        linked = (
            Exists(products.filter(image_id=OuterRef("pk")))
            | Exists(drafts.filter(image_id=OuterRef("pk")))
            | Exists(revisions.filter(image_id=OuterRef("pk")))
        )
        images = images.filter(linked if usage == "used" else ~linked)
    images = images.select_related("uploaded_by").only(
        "alt", "width", "height", "folder__name", "created_at", "uploaded_by__username",
    ).annotate(
        byte_size=Length("body"),
        has_original=Exists(ContentImageFile.objects.filter(image_id=OuterRef("pk"), kind=ContentImageFile.Kind.ORIGINAL)),
    ).prefetch_related(
        Prefetch("product_set", products.order_by("name", "pk")[:limit + 1], to_attr="linked_products"),
        Prefetch("contentpage_set", drafts.order_by("title", "pk")[:limit + 1], to_attr="linked_drafts"),
        Prefetch("contentrevision_set", revisions.order_by("-created_at", "pk")[:limit + 1], to_attr="linked_revisions"),
    )
    rows = images[:100]
    for image in rows:
        references = image.linked_products + image.linked_drafts + image.linked_revisions
        image.usage_labels = usage_labels(references)[:limit]
        image.more_references = len(references) > limit
    return rows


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
        raise Problem("image_in_use", "Изображение связано с товарами или контентом.", 409,
                      dependencies=usage_labels(exc.protected_objects)[:30]) from None
    except IntegrityError:
        raise Problem("image_in_use", "Изображение связано с товарами или контентом.", 409) from None


def describe(row):
    url = reverse("content_image", args=(row.pk,))
    variants = {kind.value: reverse("content_image_rendition", args=(row.pk, kind)) for kind in RENDITION_SIZES}
    variants["detail"] = url
    return {"id": str(row.pk), "alt": row.alt, "url": url, "width": row.width, "height": row.height,
            "variants": variants}


def file_response(body, content_type):
    response = HttpResponse(bytes(body), content_type=content_type)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    return response


def image_response(image_id, *, preview_user=None, size=None, user=None, channel="web"):
    if size is not None and size not in RENDITION_SIZES:
        raise missing()
    if preview_user is not None:
        require_permission(preview_user, "change")
    elif not (Product.objects.filter(image_id=image_id, active=True).exists()
              or any(public_queryset(surface).filter(image_id=image_id).exists() for surface in ("web", "mobile"))
              or (user and user.is_authenticated and visible_banners(channel, user, image_id=image_id).exists())
              or (user and user.is_authenticated and partner_offers(channel).filter(image_id=image_id).exists()
                  and can_view_partner_offers(user))):
        raise missing()
    if size is not None:
        body = ContentImageFile.objects.filter(image_id=image_id, kind=size).values_list("body", flat=True).first()
        if body is not None:
            return file_response(body, "image/png")
    row = ContentImage.objects.filter(pk=image_id).only("body").first()
    if row is None:
        raise missing()
    return file_response(row.body, "image/png")


def original_response(user, image_id):
    require_permission(user, "change")
    original = ContentImageFile.objects.filter(image_id=image_id, kind=ContentImageFile.Kind.ORIGINAL).first()
    if original is None:
        raise missing()
    response = file_response(original.body, "application/octet-stream")
    response["Content-Disposition"] = content_disposition_header(True, original.filename)
    return response

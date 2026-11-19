import re
import unicodedata

from django.db import transaction

from .contracts import Problem, bad_input, check_version, forbidden, missing, text_field
from .models import DeliveryZone


PERMISSION = "commerce.manage_delivery_zones"


def normalize(address):
    normalized = unicodedata.normalize("NFKC", address)
    return re.sub(r"\s*,\s*", ", ", " ".join(normalized.split())).casefold()


def view(zone):
    return {"id": str(zone.pk), "name": zone.name, "version": zone.version}


def audit_view(zone):
    return {"name": zone.name, "active": zone.active, "address_count": len(zone.addresses)}


def listing(user):
    if not user.has_perm(PERMISSION):
        raise forbidden()
    return DeliveryZone.objects.order_by("name", "pk")


@transaction.atomic
def save(user, data, zone_id=None):
    rows = listing(user)
    zone = DeliveryZone()
    before = None
    if zone_id:
        zone = rows.select_for_update().filter(pk=zone_id).first()
        if zone is None:
            raise missing()
        check_version(zone, data)
        before = audit_view(zone)
        zone.version += 1
    raw = text_field(data, "addresses", 30000, required=False)
    addresses = [line.strip() for line in raw.splitlines() if line.strip()]
    keys = [normalize(line) for line in addresses]
    active = data.get("active") == "on"
    if len(addresses) > 200 or len(keys) != len(set(keys)) or any(len(line) > 400 for line in addresses) or (active and not addresses):
        raise bad_input("addresses")
    reason = text_field(data, "reason", 400)
    zone.name, zone.addresses, zone.active = text_field(data, "name", 140), addresses, active
    zone.save()
    zone.history.create(actor=user, version=zone.version, before=before or {}, after=audit_view(zone), reason=reason)
    return zone


def active_zones():
    return DeliveryZone.objects.filter(active=True)


def check_window_address(window, address, *, lock=False):
    if window is None or window.zone_id is None:
        return None
    rows = active_zones()
    if lock:
        rows = rows.select_for_update()
    zone = rows.filter(pk=window.zone_id).first()
    if zone is None:
        raise Problem("delivery_unavailable", "Зона выбранного интервала недоступна.", 409)
    if address is not None and normalize(address) not in {normalize(item) for item in zone.addresses}:
        raise Problem("address_outside_zone", "Адрес не входит в выбранную зону доставки.", 409)
    return view(zone)

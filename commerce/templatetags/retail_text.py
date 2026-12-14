from django import template
from django.utils.html import json_script
from django.utils.safestring import mark_safe

from commerce import retail_ui
from commerce.access import buyer_browser


register = template.Library()


@register.simple_tag(takes_context=True)
def retail(context, text):
    return retail_ui.translate(context.get("language"), text)


@register.simple_tag(takes_context=True)
def retail_buyer(context):
    return buyer_browser(context["request"].user)


register.filter("som", retail_ui.som)


@register.simple_tag(takes_context=True)
def retail_format(context, text, *values):
    return retail(context, text).format(*values)


@register.simple_tag(takes_context=True)
def retail_state(context, state, kind="order"):
    if not context.get("retail_ui") and kind != "claim":
        return state
    states = retail_ui.CLAIM_STATES if kind == "claim" else retail_ui.ORDER_STATES
    return retail(context, states.get(state, "Статус обновляется"))


@register.simple_tag
def json_ld(value):
    return mark_safe(json_script(value).replace('type="application/json"', 'type="application/ld+json"', 1))

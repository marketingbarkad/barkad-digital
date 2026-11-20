from django import template

from commerce import retail_ui


register = template.Library()


@register.simple_tag(takes_context=True)
def retail(context, text):
    return retail_ui.translate(context.get("language"), text)


@register.simple_tag(takes_context=True)
def retail_state(context, state, kind="order"):
    if not context.get("retail_ui"):
        return state
    states = retail_ui.CLAIM_STATES if kind == "claim" else retail_ui.ORDER_STATES
    return retail(context, states.get(state, "Статус обновляется"))

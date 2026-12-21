from django import template

register = template.Library()


@register.filter
def dictget(mapping, key):
    """Dictionary lookup by a variable key (Django templates only support dotted/literal keys)."""
    if mapping is None:
        return None
    return mapping.get(key)


@register.filter
def num(value, digits=3):
    """Fixed-decimal number, or "n/a" when the engine returns None (e.g. LSI when Ca or HCO3 is zero)."""
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.{int(digits)}f}"
    except (TypeError, ValueError):
        return value

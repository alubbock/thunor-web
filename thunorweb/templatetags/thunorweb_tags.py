import json

from django import template
from django.core.serializers import serialize
from django.db.models.query import QuerySet
from django.utils.safestring import mark_safe
import sentry_sdk

import thunorweb

register = template.Library()


@register.filter
def jsonify(obj):
    if isinstance(obj, QuerySet):
        return serialize('json', obj)
    return mark_safe(json.dumps(obj))


@register.simple_tag
def sentry_environment():
    return sentry_sdk.get_client().options['environment']


@register.simple_tag
def sentry_public_dsn():
    return sentry_sdk.get_client().options['dsn']


@register.simple_tag
def thunorweb_version():
    return thunorweb.__version__


@register.filter
def get_item(dictionary, key):
    return dictionary.get(key)


@register.filter
def startswith(text, starts):
    if isinstance(text, str):
        return text.startswith(starts)
    return False

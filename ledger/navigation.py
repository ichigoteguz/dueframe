from django.utils.http import url_has_allowed_host_and_scheme


def return_location(request, fallback=None):
    target = request.GET.get('next', '')
    if target.startswith('/') and url_has_allowed_host_and_scheme(target, allowed_hosts=set()):
        return target
    return fallback

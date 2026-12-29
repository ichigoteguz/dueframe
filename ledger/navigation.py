from django.utils.http import url_has_allowed_host_and_scheme


def return_location(request, fallback=None):
    target = request.GET.get('next', '')
    # An explicit origin travels with the URL, rather than session-global state or
    # Referer (which can be missing or change on a failed submission). Allow only
    # local absolute paths; reject ambiguous slash and control-character forms.
    if (target.startswith('/') and not target.startswith(('//', '/\\'))
            and not any(ord(char) < 32 or ord(char) == 127 for char in target)
            and url_has_allowed_host_and_scheme(target, allowed_hosts=set())):
        return target
    return fallback

from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpResponseNotFound, HttpResponse


AGENT_MCP_PATH = '/agent/mcp'
AGENT_METADATA_PATH = '/.well-known/oauth-protected-resource/agent/mcp'


def is_agent_host(request):
    origin = settings.AGENT_PUBLIC_ORIGIN
    return bool(origin and request.get_host().lower() == urlsplit(origin).netloc.lower())


class AgentHostBoundary:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if is_agent_host(request) and request.path not in (AGENT_MCP_PATH, AGENT_METADATA_PATH):
            return HttpResponseNotFound()
        return self.get_response(request)


class PrivacyHeaders:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path not in ('/manifest.webmanifest', '/sw.js', '/offline/'):
            response['Cache-Control'] = 'no-store, private'
        response['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        )
        return response


class UpdateMaintenance:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (settings.UPDATE_DIR and request.path not in ('/health/', '/about/update-status/')
                and (settings.UPDATE_DIR / 'public' / 'maintenance').exists()):
            return HttpResponse('Dueframe is restarting to install an update. Try again in a moment.',
                                status=503, content_type='text/plain', headers={'Retry-After': '5'})
        return self.get_response(request)

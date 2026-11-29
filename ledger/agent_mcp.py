import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote_plus, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.core.exceptions import RequestDataTooBig, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.http import Http404, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_safe

from .agent_data import (AgentPermissionError, analyze, list_accounts, list_categories, records, submit_change, visible_accounts)
from .middleware import AGENT_MCP_PATH, AGENT_METADATA_PATH, is_agent_host
from .models import AgentChange, AgentGrant, TransactionKind
from .services import MAX_CENTS

MODERN_VERSION = '2026-07-28'
LEGACY_VERSIONS = ('2025-11-25', '2025-06-18')
SERVER_INFO = {'name': 'dueframe', 'title': 'Dueframe', 'version': '1.0.0'}
OAUTH_SCOPE = 'dueframe.agent'
MAX_BODY = 256 * 1024
ID = {'type': 'integer', 'minimum': 1, 'maximum': 2**53 - 1}
CENTS = {'type': 'integer', 'minimum': 1, 'maximum': MAX_CENTS}
DAY = {'type': 'string', 'minLength': 10, 'maxLength': 10}
DESCRIPTION = {'type': 'string', 'minLength': 1, 'maxLength': 180}
KIND = {'enum': TransactionKind.values}
REQUEST_ID = {'type': 'string', 'minLength': 1, 'maxLength': 80}
REVISION = {'type': 'string', 'minLength': 3, 'maxLength': 64}
OPTIONAL_ID = {**ID, 'type': ['integer', 'null']}
PAGE = {'limit': {**ID, 'maximum': 100}, 'after_id': ID}


def schema(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


def tool(description, input_schema, read_only=True):
    return {'description': description, 'inputSchema': input_schema,
            'annotations': {'readOnlyHint': read_only, 'destructiveHint': False,
                            'idempotentHint': True, 'openWorldHint': False}}


TOOLS = {
    'list_accounts': tool('List the Dueframe accounts authorized for this agent.', schema(PAGE)),
    'list_categories': tool('List spending categories and IDs.', schema(PAGE)),
    'get_records': tool('Read posted transactions, dated balances, card statements, obligations, or global budget limits. Amounts are USD cents.',
                        schema({**PAGE, 'dataset': {'enum': ['transactions', 'balances', 'statements', 'obligations', 'budgets']},
                                'account_id': ID, 'start_on': DAY, 'end_on': DAY}, ('dataset', 'start_on', 'end_on'))),
    'analyze': tool('Calculate an authorized account’s cash forecast or monthly budget activity with Dueframe’s calculation rules.',
                    schema({'account_id': ID, 'analysis': {'enum': ['forecast', 'budget']},
                            'days': {**ID, 'maximum': 90}, 'month_on': DAY}, ('account_id', 'analysis'))),
    'get_change': tool('Check the status of a change submitted by this agent.', schema({'request_id': REQUEST_ID}, ('request_id',))),
    'create_transaction': tool('Record or propose a posted transaction. Use stage_import for external statements and possible duplicates.',
                               schema({'request_id': REQUEST_ID, 'account_id': ID, 'posted_on': DAY, 'description': DESCRIPTION,
                                       'kind': KIND, 'amount_cents': CENTS, 'category_id': OPTIONAL_ID},
                                      ('request_id', 'account_id', 'posted_on', 'description', 'kind', 'amount_cents')), False),
    'set_category': tool('Change or propose the category of a transaction. Use its revision from get_records.',
                         schema({'request_id': REQUEST_ID, 'transaction_id': ID, 'category_id': OPTIONAL_ID,
                                 'expected_revision': REVISION},
                                ('request_id', 'transaction_id', 'category_id', 'expected_revision')), False),
    'set_budget': tool('Set or propose a global category limit for a month. Use the current revision or "new".',
                       schema({'request_id': REQUEST_ID, 'category_id': ID, 'month_on': DAY,
                               'limit_cents': {**CENTS, 'minimum': 0}, 'expected_revision': REVISION},
                              ('request_id', 'category_id', 'month_on', 'limit_cents', 'expected_revision')), False),
    'stage_import': tool('Submit authorized external records to the owner’s import review. A stable external_id improves duplicate detection.',
                         schema({'request_id': REQUEST_ID, 'account_id': ID, 'source': {'type': 'string', 'minLength': 1, 'maxLength': 80},
                                 'records': {'type': 'array', 'minItems': 1, 'maxItems': 200,
                                             'items': schema({'posted_on': DAY, 'description': DESCRIPTION, 'amount_cents': CENTS,
                                                              'kind': KIND, 'external_id': DESCRIPTION},
                                                             ('posted_on', 'description', 'amount_cents', 'kind'))}},
                                ('request_id', 'account_id', 'source', 'records')), False),
}
READ_ACTIONS = {'list_accounts': list_accounts, 'list_categories': list_categories, 'get_records': records, 'analyze': analyze}


def validate(value, spec, name='arguments'):
    kinds = spec.get('type')
    if isinstance(kinds, str):
        kinds = [kinds]
    types = {'integer': int, 'string': str, 'object': dict, 'array': list, 'null': type(None)}
    if ((kinds and type(value) not in [types[kind] for kind in kinds])
            or ('enum' in spec and value not in spec['enum'])):
        raise ValidationError(f'Invalid {name}.')
    if type(value) is int and not spec.get('minimum', value) <= value <= spec.get('maximum', value):
        raise ValidationError(f'Invalid {name}.')
    if isinstance(value, str) and not spec.get('minLength', 0) <= len(value) <= spec.get('maxLength', len(value)):
        raise ValidationError(f'Invalid {name}.')
    if isinstance(value, list) and 'items' in spec:
        if not spec['minItems'] <= len(value) <= spec['maxItems']:
            raise ValidationError(f'Invalid {name} size.')
        for entry in value:
            validate(entry, spec['items'], 'import record')
    if isinstance(value, dict) and 'properties' in spec:
        if not set(spec['required']) <= set(value) <= set(spec['properties']):
            raise ValidationError(f'{name.capitalize()} are missing required fields or include unsupported fields.')
        for key, item in value.items():
            validate(item, spec['properties'][key], key)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def introspect(token):
    try:
        secret = Path(settings.AGENT_OAUTH_SECRET_FILE).read_text(encoding='utf-8').strip()
        if not secret:
            return {}
        credentials = f'{quote_plus(settings.AGENT_OAUTH_CLIENT)}:{quote_plus(secret)}'
        encoded = base64.b64encode(credentials.encode()).decode()
        request = Request(settings.AGENT_OAUTH_INTROSPECTION, data=urlencode({'token': token}).encode(),
                          headers={'Authorization': f'Basic {encoded}', 'Accept': 'application/json'})
        with build_opener(NoRedirect()).open(request, timeout=4) as response:
            payload = json.loads(response.read(16385))
        return payload if isinstance(payload, dict) else {}
    except (OSError, URLError, ValueError, RecursionError):
        return {}


def grant_for(request):
    header = request.headers.get('Authorization', '')
    match = re.fullmatch(r'Bearer ([a-zA-Z0-9._~+/-]{16,4096}={0,2})', header, re.I)
    if not match:
        return None
    token = match[1]
    grants = AgentGrant.objects.filter(revoked_at__isnull=True)
    if not is_agent_host(request):
        if token.startswith('df_'):
            return grants.filter(token_digest=hashlib.sha256(token.encode()).hexdigest(), oauth_client='').first()
        return None
    if token.startswith('df_') or not request.is_secure():
        return None
    claims = introspect(token)
    audience = claims.get('aud')
    expected = settings.AGENT_PUBLIC_ORIGIN + AGENT_MCP_PATH
    expiration = claims.get('exp')
    scope = claims.get('scope')
    client, subject = claims.get('client_id'), claims.get('sub')
    if (claims.get('active') is not True or claims.get('iss', settings.AGENT_OAUTH_ISSUER) != settings.AGENT_OAUTH_ISSUER
            or not (audience == expected or isinstance(audience, list) and expected in audience)
            or type(expiration) is not int or expiration <= timezone.now().timestamp()
            or not isinstance(scope, str) or OAUTH_SCOPE not in scope.split()
            or not isinstance(client, str) or not client or not isinstance(subject, str) or not subject):
        return None
    return grants.filter(oauth_client=client, oauth_subject=subject).first()


@require_safe
def protected_resource(request):
    if not is_agent_host(request) or not request.is_secure():
        raise Http404
    return JsonResponse({'resource': settings.AGENT_PUBLIC_ORIGIN + AGENT_MCP_PATH,
                         'authorization_servers': [settings.AGENT_OAUTH_ISSUER],
                         'scopes_supported': [OAUTH_SCOPE], 'bearer_methods_supported': ['header']})


def rpc_error(identifier, code, message, status=200, data=None):
    error = {'code': code, 'message': message}
    if data is not None:
        error['data'] = data
    return JsonResponse({'jsonrpc': '2.0', 'id': identifier, 'error': error}, status=status)


def change_result(grant, change):
    result = change.after if change.state == AgentChange.State.APPLIED else None
    if result and (change.operation not in grant.write_modes
                   or ('account_id' in result and not visible_accounts(grant).filter(pk=result['account_id']).exists())
                   or (change.operation == 'set_category' and 'transactions' not in grant.datasets)
                   or (change.operation == 'set_budget' and 'budgets' not in grant.datasets)):
        result = None
    return {'request_id': change.request_id, 'state': change.state,
            'result': result, 'message': change.message}


def call_tool(grant, name, arguments):
    validate(arguments, TOOLS[name]['inputSchema'])
    if name in READ_ACTIONS:
        return READ_ACTIONS[name](grant, arguments)
    if name == 'get_change':
        change = grant.changes.filter(request_id=arguments['request_id']).first()
        if change is None:
            raise ValidationError('No change was found for that request ID.')
        return change_result(grant, change)
    request_id = arguments.pop('request_id')
    return change_result(grant, submit_change(grant, name, request_id, arguments))


def tool_list(grant):
    permitted = {'list_accounts', 'get_change'}
    if grant.datasets:
        permitted.add('get_records')
    if 'forecast' in grant.datasets or {'transactions', 'budgets'} <= set(grant.datasets):
        permitted.add('analyze')
    if set(grant.datasets) & {'transactions', 'budgets'} or set(grant.write_modes) & {
        'set_budget', 'set_category', 'create_transaction',
    }:
        permitted.add('list_categories')
    permitted.update(grant.write_modes)
    return {name: TOOLS[name] for name in sorted(permitted) if name in TOOLS}


def header_value(value):
    if value.startswith('=?base64?') and value.endswith('?='):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode()
        except (ValueError, UnicodeError):
            return ''
    return value


@csrf_exempt  # This endpoint accepts bearer authorization only, never a browser session.
@require_POST
def mcp_endpoint(request):
    origin = request.headers.get('Origin')
    if origin and origin != f'{request.scheme}://{request.get_host()}':
        return HttpResponse(status=403)
    if (request.content_type != 'application/json'
            or not request.headers.get('Content-Length', '0').isdigit()
            or int(request.headers.get('Content-Length', '0')) > MAX_BODY):
        return HttpResponse(status=400)
    grant = grant_for(request)
    if grant is None:
        response = HttpResponse(status=401)
        challenge = 'Bearer'
        if is_agent_host(request):
            challenge += f' resource_metadata="{settings.AGENT_PUBLIC_ORIGIN}{AGENT_METADATA_PATH}", scope="{OAUTH_SCOPE}"'
        response['WWW-Authenticate'] = challenge
        return response
    try:
        body = request.body
        if len(body) > MAX_BODY:
            return HttpResponse(status=413)
        message = json.loads(body)
    except (UnicodeError, ValueError, RecursionError, RequestDataTooBig):
        return rpc_error(None, -32700, 'Invalid JSON.', 400)
    if not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or not isinstance(message.get('method'), str):
        return rpc_error(None, -32600, 'Invalid MCP request.', 400)
    method, identifier, params = message['method'], message.get('id'), message.get('params', {})
    if 'id' not in message:
        if method in ('notifications/initialized', 'notifications/cancelled'):
            return HttpResponse(status=202)
        return HttpResponse(status=400)
    if type(identifier) not in (str, int) or not isinstance(params, dict):
        return rpc_error(None, -32600, 'Invalid MCP request.', 400)
    version = request.headers.get('MCP-Protocol-Version')
    meta = params.get('_meta', {})
    if not isinstance(meta, dict):
        return rpc_error(identifier, -32602, 'Invalid request metadata.', 400)
    modern = version == MODERN_VERSION or method == 'server/discover'
    if modern:
        if (version != MODERN_VERSION or request.headers.get('Mcp-Method') != method
                or meta.get('io.modelcontextprotocol/protocolVersion') != MODERN_VERSION
                or (method == 'tools/call' and header_value(request.headers.get('Mcp-Name', '')) != params.get('name'))):
            return rpc_error(identifier, -32020, 'MCP request headers and body do not match.', 400)
    elif version and version not in LEGACY_VERSIONS:
        return rpc_error(identifier, -32022, 'Unsupported MCP protocol version.', 400,
                         {'supportedVersions': [MODERN_VERSION, *LEGACY_VERSIONS]})

    if method == 'initialize' and not modern:
        requested = params.get('protocolVersion')
        if not isinstance(requested, str):
            return rpc_error(identifier, -32602, 'Missing MCP protocol version.')
        result = {'protocolVersion': requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0],
                  'capabilities': {'tools': {}}, 'serverInfo': SERVER_INFO}
    elif method == 'server/discover':
        result = {'supportedVersions': [MODERN_VERSION], 'capabilities': {'tools': {}},
                  '_meta': {'io.modelcontextprotocol/serverInfo': SERVER_INFO}}
    elif method == 'tools/list':
        result = {'tools': [{'name': name, **definition} for name, definition in tool_list(grant).items()]}
    elif method == 'tools/call':
        name = params.get('name')
        if not isinstance(name, str) or name not in tool_list(grant):
            return rpc_error(identifier, -32602, 'This tool is unavailable for this agent.')
        try:
            payload = call_tool(grant, name, params.get('arguments', {}))
            result = {'structuredContent': payload, 'content': [{'type': 'text', 'text': json.dumps(payload, cls=DjangoJSONEncoder)}]}
        except (AgentPermissionError, ValidationError) as error:
            detail = ' '.join(error.messages) if isinstance(error, ValidationError) else str(error)
            result = {'isError': True, 'content': [{'type': 'text', 'text': detail}]}
    elif method == 'ping':
        result = {}
    else:
        return rpc_error(identifier, -32601, 'Unknown MCP method.')
    if modern:
        result['resultType'] = 'complete'
    return JsonResponse({'jsonrpc': '2.0', 'id': identifier, 'result': result})

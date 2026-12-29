import os
import secrets
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.getenv('DUEFRAME_DEBUG') == '1'
REVIEW_MODE = os.getenv('DUEFRAME_REVIEW') == '1'
local_root = Path(os.getenv('LOCALAPPDATA') or Path.home() / '.local' / 'share')
DATA_DIR = Path(os.getenv('DUEFRAME_DATA_DIR', local_root / 'Dueframe')).resolve()
if DATA_DIR.is_relative_to(BASE_DIR) and not DEBUG:
    raise ImproperlyConfigured('Set DUEFRAME_DATA_DIR outside the checkout.')
DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
BACKUP_DIR = Path(os.getenv('DUEFRAME_BACKUP_DIR', DATA_DIR / 'backups')).resolve()
UPDATE_DIR = Path(value) if (value := os.getenv('DUEFRAME_UPDATE_DIR')) else None
if BACKUP_DIR.is_relative_to(BASE_DIR) and not DEBUG:
    raise ImproperlyConfigured('Set DUEFRAME_BACKUP_DIR outside the checkout.')

SECRET_KEY = os.getenv('DUEFRAME_SECRET_KEY')
if not SECRET_KEY:
    secret_path = DATA_DIR / 'session.key'
    if not secret_path.exists():
        with tempfile.NamedTemporaryFile(mode='w', encoding='ascii', dir=DATA_DIR, delete=False) as secret_file:
            secret_file.write(secrets.token_urlsafe(64))
        pending_secret = Path(secret_file.name)
        try:
            if os.name == 'nt':
                pending_secret.rename(secret_path)
            else:
                os.link(pending_secret, secret_path)
        except FileExistsError:
            pass
        finally:
            pending_secret.unlink(missing_ok=True)
    try:
        secret_path.chmod(0o600)
    except OSError:
        if os.name != 'nt':
            raise
    SECRET_KEY = secret_path.read_text(encoding='ascii').strip()
if len(SECRET_KEY) < 50:
    raise ImproperlyConfigured('Dueframe requires a persistent secret of at least 50 characters.')

ALLOWED_HOSTS = os.getenv('DUEFRAME_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')
NTFY_TOPIC_URL = os.getenv('DUEFRAME_NTFY_TOPIC_URL', '').strip()
NTFY_TOKEN = os.getenv('DUEFRAME_NTFY_TOKEN', '').strip()
NTFY_TOKEN_FILE = os.getenv('DUEFRAME_NTFY_TOKEN_FILE', '').strip()
PLAID_MODE = os.getenv('DUEFRAME_PLAID_MODE', '').strip()
PLAID_CLIENT_ID = os.getenv('DUEFRAME_PLAID_CLIENT_ID', '').strip()
PLAID_SECRET_FILE = os.getenv('DUEFRAME_PLAID_SECRET_FILE', '').strip()
AGENT_PUBLIC_ORIGIN = os.getenv('DUEFRAME_AGENT_PUBLIC_ORIGIN', '').rstrip('/')
AGENT_OAUTH_ISSUER = os.getenv('DUEFRAME_AGENT_OAUTH_ISSUER', '')
AGENT_OAUTH_INTROSPECTION = os.getenv('DUEFRAME_AGENT_OAUTH_INTROSPECTION', '')
AGENT_OAUTH_CLIENT = os.getenv('DUEFRAME_AGENT_OAUTH_CLIENT', '')
AGENT_OAUTH_SECRET_FILE = os.getenv('DUEFRAME_AGENT_OAUTH_SECRET_FILE', '')
if AGENT_PUBLIC_ORIGIN:
    agent_origin = urlsplit(AGENT_PUBLIC_ORIGIN)
    for agent_url in (AGENT_PUBLIC_ORIGIN, AGENT_OAUTH_ISSUER, AGENT_OAUTH_INTROSPECTION):
        parts = urlsplit(agent_url)
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.query or parts.fragment:
            raise ImproperlyConfigured('Hosted agent access requires explicit HTTPS URLs without credentials.')
    if (agent_origin.path or agent_origin.hostname in ALLOWED_HOSTS
            or not AGENT_OAUTH_CLIENT or not AGENT_OAUTH_SECRET_FILE):
        raise ImproperlyConfigured('Configure the hosted agent origin and OAuth introspection service account.')
    ALLOWED_HOSTS.append(agent_origin.hostname)
INSTALLED_APPS = [
    'django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions',
    'django.contrib.messages', 'django.contrib.staticfiles', 'ledger',
]
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware', 'ledger.middleware.AgentHostBoundary',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware', 'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware', 'ledger.middleware.PrivacyHeaders',
    'ledger.middleware.UpdateMaintenance',
]
ROOT_URLCONF = 'dueframe.urls'
TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [BASE_DIR / 'templates'], 'APP_DIRS': True,
    'OPTIONS': {'context_processors': [
        'django.template.context_processors.request', 'django.contrib.auth.context_processors.auth',
        'django.contrib.messages.context_processors.messages',
        'ledger.bank_notices.bank_review_notice',
    ]},
}]
WSGI_APPLICATION = 'dueframe.wsgi.application'
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': DATA_DIR / 'dueframe.sqlite3',
                         'OPTIONS': {'timeout': 15, 'transaction_mode': 'IMMEDIATE'}}}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
AUTH_PASSWORD_VALIDATORS = [{'NAME': f'django.contrib.auth.password_validation.{name}'} for name in (
    'UserAttributeSimilarityValidator', 'MinimumLengthValidator', 'CommonPasswordValidator', 'NumericPasswordValidator',
)]
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'America/New_York'
USE_TZ = True
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'login'
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SECURE_SSL_REDIRECT = not DEBUG
SECURE_REDIRECT_EXEMPT = [r'^health/$']
SECURE_HSTS_SECONDS = 0 if DEBUG else 2_592_000
if os.getenv('DUEFRAME_TRUST_PROXY') == '1':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_REFERRER_POLICY = 'same-origin'
DATA_UPLOAD_MAX_MEMORY_SIZE = 9 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 8 * 1024 * 1024

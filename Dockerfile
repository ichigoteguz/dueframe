FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 dueframe \
    && useradd --uid 10001 --gid dueframe --no-create-home dueframe \
    && mkdir -p /var/lib/dueframe /backups /app/staticfiles \
    && chown -R dueframe:dueframe /var/lib/dueframe /backups /app/staticfiles \
    && chmod 700 /var/lib/dueframe
COPY . .
USER dueframe

CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py collectstatic --noinput && exec gunicorn dueframe.wsgi:application --bind 0.0.0.0:8000 --workers 1 --threads 4"]

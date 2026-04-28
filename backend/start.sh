#!/bin/bash
set -e

echo "Running migrations..."
python manage.py migrate

echo "Seeding merchants..."
python manage.py seed_merchants

echo "Starting Celery worker in background..."
celery -A config worker --loglevel=info --concurrency=2 &

echo "Starting Gunicorn..."
gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 2

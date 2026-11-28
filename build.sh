#!/usr/bin/env bash
# Script de construcción para Render (u otro servidor Linux)
set -o errexit
pip install -r requirements.txt
python manage.py collectstatic --no-input
python manage.py migrate --no-input

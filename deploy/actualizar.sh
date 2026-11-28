#!/usr/bin/env bash
# Publica la última versión desde GitHub. Uso en el VPS: bash /opt/novapay/deploy/actualizar.sh
set -euo pipefail
cd /opt/novapay
sudo -u novapay git pull --ff-only
sudo -u novapay venv/bin/pip install -r requirements.txt
sudo -u novapay venv/bin/python manage.py migrate --no-input
sudo -u novapay venv/bin/python manage.py collectstatic --no-input
sudo -u novapay venv/bin/python manage.py test --noinput
systemctl restart novapay
echo "NovaPay actualizado."

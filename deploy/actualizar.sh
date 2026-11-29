#!/usr/bin/env bash
# Publica la última versión desde GitHub. Uso en el VPS (como root):
#   cd /opt/novapay && sudo -u novapay git pull && bash deploy/actualizar.sh
set -euo pipefail
cd /opt/novapay
sudo -u novapay git pull --ff-only
sudo -u novapay venv/bin/pip install -r requirements.txt
sudo -u novapay venv/bin/python manage.py migrate --no-input
sudo -u novapay venv/bin/python manage.py collectstatic --no-input
sudo -u novapay venv/bin/python manage.py check --deploy

# Si cambiaron los servicios o timers (por ejemplo el respaldo diario), se instalan los nuevos
cp deploy/novapay.service deploy/novapay-tareas.service deploy/novapay-tareas.timer \
   deploy/novapay-respaldo.service deploy/novapay-respaldo.timer /etc/systemd/system/
install -d -o postgres -g postgres -m 700 /var/backups/novapay
systemctl daemon-reload

systemctl restart novapay
echo "NovaPay actualizado."

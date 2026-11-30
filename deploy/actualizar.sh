#!/usr/bin/env bash
# Publica la última versión desde GitHub. Uso en el VPS (como root):
#   cd /opt/novapay && bash deploy/actualizar.sh
set -euo pipefail
cd /opt/novapay
sudo -u novapay git pull --ff-only

# El administrador de Django no queda en /admin/: se genera una ruta difícil de adivinar una sola vez
if ! grep -q '^NOVAPAY_ADMIN_URL=' .env; then
  RUTA="gestion-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
  printf '\n# Ruta del administrador de Django (no la publiques)\nNOVAPAY_ADMIN_URL=%s\n' "$RUTA" >> .env
  echo "   Nueva ruta del administrador: https://<tu-dominio>/$RUTA/"
fi

sudo -u novapay venv/bin/pip install -r requirements.txt
sudo -u novapay venv/bin/python manage.py migrate --no-input
sudo -u novapay venv/bin/python manage.py collectstatic --no-input --clear
sudo -u novapay venv/bin/python manage.py check --deploy

# Si cambiaron los servicios o timers (por ejemplo el respaldo diario), se instalan los nuevos
cp deploy/novapay.service deploy/novapay-tareas.service deploy/novapay-tareas.timer \
   deploy/novapay-respaldo.service deploy/novapay-respaldo.timer /etc/systemd/system/
install -d -o postgres -g postgres -m 700 /var/backups/novapay
systemctl daemon-reload

# nginx no informa su versión en las respuestas ni en las páginas de error
cp deploy/nginx-seguridad.conf /etc/nginx/conf.d/novapay-seguridad.conf
nginx -t && systemctl reload nginx

systemctl restart novapay
echo "NovaPay actualizado."
echo "Administrador de Django: https://<tu-dominio>/$(grep '^NOVAPAY_ADMIN_URL=' .env | cut -d= -f2)/"

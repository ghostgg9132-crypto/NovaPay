#!/usr/bin/env bash
# Instala NovaPay en un VPS Ubuntu 24.04 (Hostinger KVM 1 o similar).
# Uso, como root en el VPS:
#   git clone https://github.com/Gervasio02/NovaPay.git /opt/novapay
#   bash /opt/novapay/deploy/instalar_vps.sh tudominio.com [correo@ejemplo.cl]
set -euo pipefail

DOMINIO="${1:?Indica el dominio, ej: novatiendabbl.tech}"
CORREO="${2:-}"
APT="apt-get -o DPkg::Lock::Timeout=900"
APP=/opt/novapay
USUARIO=novapay

echo "== Paquetes del sistema"
$APT update
DEBIAN_FRONTEND=noninteractive $APT install -y \
  python3 python3-venv python3-pip postgresql nginx certbot python3-certbot-nginx \
  ufw unattended-upgrades git
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "== Firewall"
ufw allow OpenSSH
ufw allow 'Nginx Full'
ufw --force enable

echo "== Usuario de la aplicación"
id -u $USUARIO >/dev/null 2>&1 || useradd --system --home $APP --shell /usr/sbin/nologin $USUARIO
chown -R $USUARIO:$USUARIO $APP

echo "== Base de datos PostgreSQL"
if [ ! -f $APP/.env ]; then
  CLAVE_DB=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
  sudo -u postgres psql -v ON_ERROR_STOP=1 <<SQL
CREATE USER novapay WITH PASSWORD '$CLAVE_DB';
CREATE DATABASE novapay OWNER novapay;
SQL
  CLAVE_APP=$(python3 -c "import secrets; print(secrets.token_urlsafe(50))")
  cat > $APP/.env <<ENV
NOVAPAY_DEBUG=0
NOVAPAY_SECRET_KEY=$CLAVE_APP
NOVAPAY_ALLOWED_HOSTS=$DOMINIO,www.$DOMINIO
NOVAPAY_URL_BASE=https://$DOMINIO
NOVAPAY_ADMIN_URL=gestion-$(python3 -c "import secrets; print(secrets.token_hex(6))")
DATABASE_URL=postgresql://novapay:$CLAVE_DB@127.0.0.1:5432/novapay?sslmode=disable

# Credenciales de PRODUCCIÓN (complétalas cuando las tengas y reinicia: systemctl restart novapay)
WEBPAY_AMBIENTE=produccion
WEBPAY_CODIGO_COMERCIO=
WEBPAY_API_KEY=
# WEBPAY_HABILITADO=0   # descomenta si aún no tienes Webpay
FLOW_AMBIENTE=produccion
FLOW_API_KEY=
FLOW_SECRET_KEY=
MERCADOPAGO_ACCESS_TOKEN=
MERCADOPAGO_WEBHOOK_SECRET=
MERCADOPAGO_CLIENT_ID=
MERCADOPAGO_CLIENT_SECRET=
MERCADOPAGO_OAUTH_PKCE=1

# Binance Pay (cuenta de comercio de la empresa)
BINANCE_PAY_API_KEY=
BINANCE_PAY_SECRET=

# USDT TRC-20: solo la dirección PÚBLICA de la billetera de la empresa (nunca la llave privada)
USDT_TRON_DIRECCION=
TRONGRID_API_KEY=

# USDT/USDC en Polygon y BSC: dirección PÚBLICA 0x... de la empresa (sirve para ambas redes)
CRIPTO_EVM_DIRECCION=
CRIPTO_EVM_REDES=polygon,bsc

# Bitcoin: solo la clave pública zpub de la billetera de la empresa (nunca la frase semilla)
BITCOIN_ZPUB=

# Correo SMTP con Brevo (smtp-relay.brevo.com): login SMTP y clave SMTP de Brevo.
# Al completarlo se activan el código de verificación y la recuperación de contraseña por correo.
NOVAPAY_EMAIL_HOST=
NOVAPAY_EMAIL_PORT=587
NOVAPAY_EMAIL_USER=
NOVAPAY_EMAIL_PASSWORD=
NOVAPAY_EMAIL_REMITENTE=NovaPay <no-responder@$DOMINIO>
NOVAPAY_EMAIL_RESPONDER_A=
ENV
  chmod 600 $APP/.env
  chown $USUARIO:$USUARIO $APP/.env
  echo "   Se creó $APP/.env (complétalo con las credenciales de producción)."
fi

echo "== Entorno Python"
sudo -u $USUARIO python3 -m venv $APP/venv
sudo -u $USUARIO $APP/venv/bin/pip install --upgrade pip
sudo -u $USUARIO $APP/venv/bin/pip install -r $APP/requirements.txt

# Mientras faltan las credenciales de Webpay de producción, Webpay se deja apagado para poder arrancar
if grep -q '^WEBPAY_CODIGO_COMERCIO=$' $APP/.env && ! grep -q '^WEBPAY_HABILITADO=0' $APP/.env; then
  sed -i 's/^WEBPAY_AMBIENTE=produccion/WEBPAY_AMBIENTE=integracion\nWEBPAY_HABILITADO=0/' $APP/.env
fi

cd $APP
sudo -u $USUARIO $APP/venv/bin/python manage.py migrate --no-input
sudo -u $USUARIO $APP/venv/bin/python manage.py collectstatic --no-input
sudo -u $USUARIO $APP/venv/bin/python manage.py check --deploy

echo "== Carpeta de respaldos"
install -d -o postgres -g postgres -m 700 /var/backups/novapay

echo "== Servicio gunicorn"
cp $APP/deploy/novapay.service /etc/systemd/system/novapay.service
cp $APP/deploy/novapay-tareas.service /etc/systemd/system/
cp $APP/deploy/novapay-tareas.timer /etc/systemd/system/
cp $APP/deploy/novapay-respaldo.service /etc/systemd/system/
cp $APP/deploy/novapay-respaldo.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now novapay novapay-tareas.timer novapay-respaldo.timer

echo "== Nginx y HTTPS"
sed "s/__DOMINIO__/$DOMINIO/g" $APP/deploy/nginx-novapay.conf > /etc/nginx/sites-available/novapay
ln -sf /etc/nginx/sites-available/novapay /etc/nginx/sites-enabled/novapay
rm -f /etc/nginx/sites-enabled/default
cp $APP/deploy/nginx-seguridad.conf /etc/nginx/conf.d/novapay-seguridad.conf
nginx -t && systemctl reload nginx
if [ -n "$CORREO" ]; then CONTACTO=(-m "$CORREO"); else CONTACTO=(--register-unsafely-without-email); fi
HTTPS_OK=0
for intento in 1 2 3 4 5 6; do
  if certbot --nginx -d "$DOMINIO" -d "www.$DOMINIO" --non-interactive --agree-tos "${CONTACTO[@]}" --redirect; then
    HTTPS_OK=1; break
  fi
  echo "   El certificado falló (intento $intento), reintento en 2 minutos (el DNS puede estar propagándose)..."
  sleep 120
done
if [ "$HTTPS_OK" = 0 ]; then
  echo "AVISO: no se pudo obtener HTTPS. Reintenta: certbot --nginx -d $DOMINIO -d www.$DOMINIO --redirect"
fi

echo
echo "Listo: https://$DOMINIO"
echo "Administrador de Django: https://$DOMINIO/$(grep '^NOVAPAY_ADMIN_URL=' $APP/.env | cut -d= -f2)/"
echo "Crea el administrador con:"
echo "  cd $APP && sudo -u $USUARIO venv/bin/python manage.py createsuperuser"

# NovaPay

Pasarela de pagos en Django para comercios chilenos. El comercio crea un
enlace de cobro, su cliente paga con **Webpay Plus**, **Flow** o
**Mercado Pago**, y NovaPay registra el pago, descuenta su comisión y lleva
el saldo que le debe liquidar al comercio.

## Ejecutar en local (Windows)

```powershell
copy .env.example .env      # solo la primera vez (deja NOVAPAY_DEBUG=1)
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Abre http://127.0.0.1:8000, crea una cuenta de comercio, crea un cobro y
abre su enlace para pagarlo. En local funcionan dos medios de prueba:

- **Webpay Plus (integración de Transbank)**, sin dinero real:
  - VISA `4051 8856 0044 6623`, CVV `123`, cualquier fecha futura → **aprobada**
  - Mastercard `5186 0595 5959 0568`, CVV `123` → **rechazada**
  - Cuando pida autenticación: RUT `11.111.111-1`, clave `123`
- **Simulador**: aprueba o rechaza con un botón, sin internet.

Para comprobar que las credenciales de cada proveedor funcionan contra sus
APIs reales (sin cobrar nada):

```powershell
python manage.py verificar_proveedores
```

## Pruebas automáticas

```powershell
python manage.py test
```

## Cómo funciona un pago (reglas de seguridad)

1. El cliente abre `/pagos/pagar/<código>/`, elige el medio y paga.
2. Se crea una `Transaccion` pendiente con una orden de compra única y se
   redirige al proveedor.
3. Al volver (retorno) o cuando el proveedor avisa (webhook), NovaPay
   **consulta la API del proveedor**. Nunca confía en lo que manda el navegador.
4. Solo se aprueba si la orden de compra y el monto coinciden con lo cobrado.
5. Es idempotente: confirmar dos veces el mismo pago no tiene efecto. Un
   segundo pago sobre un cobro ya pagado se reembolsa solo.
6. Un pago que se aprueba tarde (después de anulado) se recupera, y un
   contracargo o reembolso hecho fuera de NovaPay saca el pago de la liquidación.
7. **En producción los proveedores en modo prueba quedan bloqueados**, y
   ningún pago de prueba se liquida nunca.
8. Los reembolsos se marcan "en proceso" antes de llamar al proveedor. Si
   no hay respuesta, quedan bloqueados para revisión manual (administrador de Django).

Todo queda registrado en **Eventos de pago** (en el administrador de Django).

## Seguridad del sitio

- **Content Security Policy** con nonce: el navegador solo ejecuta los scripts de NovaPay
  (`static/app.js`) y el antifraude de Mercado Pago. No hay JavaScript ni estilos en línea.
- **Administrador de Django en una ruta secreta** (`NOVAPAY_ADMIN_URL`). `deploy/actualizar.sh`
  la genera la primera vez y la muestra al terminar. El panel de operación diario sigue en `/administracion/`.
- Páginas de error propias (400, 403, 404, 500 y formulario vencido), sin rastros del framework.
- Las páginas con sesión iniciada no se guardan en caché (`Cache-Control: no-store`),
  hay `Permissions-Policy` y nginx no muestra su versión.
- El comercio ve nombres de medios de pago y eventos para personas, nunca claves internas
  ni respuestas crudas de los proveedores. Los errores técnicos solo quedan en el registro del servidor.

## Publicar en un VPS de Hostinger (Ubuntu 24.04)

1. El código está en github.com/ghostgg9132-crypto/novapay (sin `.env` ni `db.sqlite3`; ya están en `.gitignore`).
2. En hPanel, apunta el dominio al VPS: registros **A** de `@` y `www` con la IP del VPS.
3. Entra al VPS por SSH como root y ejecuta:

```bash
git clone https://github.com/ghostgg9132-crypto/novapay.git /opt/novapay
bash /opt/novapay/deploy/instalar_vps.sh novatiendabbl.tech
cd /opt/novapay && sudo -u novapay venv/bin/python manage.py createsuperuser
```

El script instala PostgreSQL, nginx, HTTPS (Let's Encrypt), firewall,
actualizaciones de seguridad automáticas, la conciliación de pagos cada 15
minutos y un respaldo diario de la base de datos (14 días, en
`/var/backups/novapay`). Crea `/opt/novapay/.env` con claves aleatorias.

Para publicar cambios (como root en el VPS):

```bash
cd /opt/novapay && sudo -u novapay git pull && bash deploy/actualizar.sh
```

Al terminar muestra la ruta del administrador de Django (`NOVAPAY_ADMIN_URL`).

## Registro de comercios

1. El comercio completa el formulario de registro y la cuenta se crea.
2. (Opcional, con `NOVAPAY_VERIFICAR_CORREO=1` y correo SMTP) antes de crear
   la cuenta se envía un **código de 6 dígitos** por correo (vence en 15
   minutos, máximo 5 intentos, reenvío cada 60 segundos).
3. La cuenta nace **en revisión**: puede entrar al panel, pero no crear
   cobros ni recibir pagos. Los administradores reciben un correo.
4. Un administrador lo aprueba en el administrador de Django → Usuarios → acción
   **"Aprobar comercios"**, y el comercio recibe un correo de aviso.
   Con **"Suspender comercios"** deja de poder cobrar, incluso con enlaces ya creados.

Sin correo SMTP configurado los avisos por correo no se envían (quedan en
el registro del servidor), pero el registro y la aprobación funcionan igual.

## Correo con Brevo

NovaPay envía sus correos por SMTP. Recomendado: **Brevo** (gratis hasta 300 al día).

1. En Brevo → **Remitentes y dominios**, agrega `novatiendabbl.tech` y copia los
   registros DNS que te muestra (código de Brevo, DKIM y DMARC) en Hostinger → DNS.
   Sin ellos los correos llegan a spam.
2. En Brevo → **SMTP y API → SMTP**, genera una **clave SMTP**.
3. En `/opt/novapay/.env`:

```bash
NOVAPAY_EMAIL_HOST=smtp-relay.brevo.com
NOVAPAY_EMAIL_PORT=587
NOVAPAY_EMAIL_USER=<login SMTP de Brevo>
NOVAPAY_EMAIL_PASSWORD=<clave SMTP de Brevo>
NOVAPAY_EMAIL_REMITENTE=NovaPay <no-responder@novatiendabbl.tech>
NOVAPAY_EMAIL_RESPONDER_A=<tu correo de soporte>
```

4. `systemctl restart novapay` y prueba:
   `sudo -u novapay venv/bin/python manage.py probar_correo tu@correo.cl`
   (con `--todos` llega una muestra de cada correo de cuentas, sin crear nada en la base de datos).

Con el correo configurado se activan solos el **código de verificación** al
registrarse y la **recuperación de contraseña** por correo.

| Correo | Cuándo | Para |
|---|---|---|
| Código de verificación (6 dígitos) | Al registrarse | Comercio nuevo |
| Bienvenida (cuenta en revisión) | Al crearse la cuenta | Comercio |
| Nuevo comercio por aprobar | Al crearse la cuenta | Administradores |
| Comercio aprobado | Al aprobarlo | Comercio |
| Link para crear contraseña nueva | «¿Olvidaste tu contraseña?» | Usuario |
| Tu contraseña fue cambiada (seguridad) | Al cambiarla con el link | Usuario |
| Recibiste un pago | Pago aprobado | Comercio |
| Te transferimos tu liquidación | Al marcarla transferida | Comercio |

Todos salen con versión HTML con la marca de NovaPay y versión de texto.

## Cobros en criptomonedas

**Binance Pay.** El cliente paga desde su app de Binance (USDT u otras
cripto) y el dinero queda en la cuenta de comercio Binance de la empresa.
Credenciales: merchant.binance.com → API Key y Secret Key →
`BINANCE_PAY_API_KEY` y `BINANCE_PAY_SECRET`. Aviso de pagos (webhook):
`https://novatiendabbl.tech/pagos/webhook/binance/` (NovaPay lo envía en
cada orden).

**USDT a billetera propia (red TRON, TRC-20).** El dinero llega directo a
la billetera de la empresa. NovaPay solo conoce la **dirección pública**
(`USDT_TRON_DIRECCION`): no guarda llaves privadas y no puede mover fondos.
Cada cobro tiene un monto único (ej. 20.004217 USDT) y NovaPay detecta la
transferencia confirmada en la blockchain (página de pago que se
actualiza sola + revisión automática cada 5 minutos). El plazo es de 60
minutos; un pago que llegue tarde se acredita igual durante 2 días.
Los reembolsos se hacen a mano desde la billetera y se confirman en
el administrador de Django → Transacciones → "Confirmar reembolso".

**USDT y USDC por Polygon y BNB Smart Chain (BEP-20).** Funciona igual que
TRON (monto único por cobro, el dinero llega directo, sin comisión de
intermediario), pero con comisiones de red de centavos. Una sola dirección
pública `0x...` de una billetera propia (MetaMask, Trust Wallet, Ledger…)
sirve para las dos redes: ponla en `CRIPTO_EVM_DIRECCION`. No uses una
dirección de depósito de un exchange. Con `CRIPTO_EVM_REDES` y
`CRIPTO_EVM_TOKENS` eliges qué medios se muestran (por defecto
`polygon,bsc` y `USDT,USDC`). NovaPay lee la blockchain con nodos públicos
gratuitos y solo acepta bloques "finalized" (no se pueden revertir); si
quieres un nodo propio o con clave (Alchemy, Ankr, dRPC), ponlo en
`CRIPTO_RPC_POLYGON` / `CRIPTO_RPC_BSC`. Quien paga necesita un poco de POL
(Polygon) o BNB (BSC) para la comisión de la red. Una transferencia que no
calza con ningún cobro queda registrada en el administrador de Django → Eventos de pago
(`cripto_sin_cobro`).

**Bitcoin a billetera propia (sin nodo ni intermediario).** NovaPay guarda
solo la **clave pública extendida zpub** de una billetera SegWit nativa
(Sparrow, Electrum, BlueWallet, Ledger/Trezor con Sparrow…) en
`BITCOIN_ZPUB`. Con ella genera una dirección `bc1q…` nueva para cada cobro,
pero no puede gastar nada. El pago se lee en mempool.space y se aprueba con
`BITCOIN_CONFIRMACIONES` confirmaciones (1 por defecto, unos 10–30 minutos).
El precio del BTC se fija por `BITCOIN_MINUTOS_PARA_PAGAR` (30 por defecto);
un pago incompleto o confirmado mucho después del plazo queda en revisión:
si aceptas el precio, usa "Marcar como revisada" y se aprueba solo.
Monto mínimo: `NOVAPAY_MONTO_MINIMO_BTC_USD` (5 USD).
Importante: como cada cobro usa una dirección nueva, sube el **gap limit**
de tu billetera (Sparrow: Settings → Advanced → Gap limit; Electrum:
`wallet.change_gap_limit(1000)` en la consola) para que vea todos los pagos.
Lightning no está incluido: requiere un nodo propio que no cabe en el VPS
actual (KVM 1).

Los cobros en CLP se convierten a USDT/USDC con el dólar del día (1 USDT ≈ 1 USD)
y a BTC con el precio del momento.

Para revisar que todo quedó bien configurado:
`sudo -u novapay venv/bin/python manage.py verificar_proveedores`.

## Pasar a cobrar dinero real

1. Contrata el producto con cada proveedor y obtén sus credenciales de producción:
   - **Transbank**: código de comercio y API Key de Webpay Plus. Como NovaPay
     cobra a nombre de varios comercios, pregunta a tu ejecutivo si corresponde
     Webpay Plus **Mall**.
   - **Flow**: apiKey y secretKey de www.flow.cl.
   - **Mercado Pago**: Access Token de producción (`APP_USR-...`).
2. Ponlas en `/opt/novapay/.env` (`WEBPAY_AMBIENTE=produccion`,
   `FLOW_AMBIENTE=produccion`), quita `WEBPAY_HABILITADO=0` y ejecuta
   `systemctl restart novapay`.
3. Ejecuta `venv/bin/python manage.py verificar_proveedores` en el VPS:
   debe decir **PRODUCCIÓN** y OK para cada uno.
4. Haz un pago real pequeño, revisa el comprobante y reembólsalo desde el panel.
5. Revisa con un abogado si recibir dinero y liquidarlo a terceros requiere
   registro ante la CMF (Ley Fintec).

Las liquidaciones de cobros en USD se registran en USD aunque el cliente
pague en CLP: al transferir, usa el dólar del día (hay riesgo cambiario).

"""Bitcoin directo a la billetera de la empresa, sin nodo propio ni intermediario.

NovaPay solo guarda la CLAVE PÚBLICA EXTENDIDA (zpub) de la billetera. Con ella
genera una dirección nueva para cada cobro (m/0/i, SegWit nativo bc1q...), igual
que haría la billetera, pero no puede gastar nada: las llaves privadas nunca
salen de la billetera de la empresa (Sparrow, Electrum, BlueWallet, Ledger...).

El pago se reconoce leyendo la dirección del cobro en una API pública Esplora
(mempool.space por defecto). Un cobro se aprueba cuando la dirección recibió al
menos el monto pedido con BITCOIN_CONFIRMACIONES confirmaciones.

El precio del Bitcoin cambia: el monto queda fijo durante
BITCOIN_MINUTOS_PARA_PAGAR. Un pago confirmado mucho después del plazo no se
aprueba solo: queda en revisión manual.
"""
import hashlib
from datetime import timedelta
from decimal import ROUND_UP, Decimal

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction as db_transaction
from django.db.models import Max
from django.utils import timezone

from .base import ErrorProveedor, ResultadoPago, solicitar
from .billetera import BilleteraPropia

REDES_BTC = {
    # red: (prefijo de la zpub, red de embit, API Esplora, explorador)
    'mainnet': ('zpub', 'main', 'https://mempool.space/api', 'https://mempool.space/tx/{txid}'),
    'testnet4': ('vpub', 'test', 'https://mempool.space/testnet4/api', 'https://mempool.space/testnet4/tx/{txid}'),
}

SATOSHIS = Decimal(100_000_000)

# Tiempo extra para que se confirme un pago enviado justo antes del plazo
GRACIA_CONFIRMACION = timedelta(hours=3)


class Bitcoin(BilleteraPropia):
    clave = 'bitcoin'
    nombre = 'Bitcoin (BTC)'
    descripcion = 'Paga con Bitcoin desde cualquier billetera o exchange (red Bitcoin).'
    moneda_cobro = 'BTC'
    red_nombre = 'Bitcoin'
    tipo_pago = 'Bitcoin'
    lectura_unica = False   # cada cobro tiene su propia dirección

    # ------------------------------------------------------------------
    # Configuración
    # ------------------------------------------------------------------

    @property
    def red(self):
        return getattr(settings, 'BITCOIN_RED', 'mainnet')

    @property
    def es_prueba(self):
        return self.red != 'mainnet'

    @property
    def zpub(self):
        return (getattr(settings, 'BITCOIN_ZPUB', '') or '').strip()

    @property
    def api(self):
        if self.red not in REDES_BTC:
            return ''
        return (getattr(settings, 'BITCOIN_API_URL', '') or REDES_BTC[self.red][2]).rstrip('/')

    @property
    def explorador_tx(self):
        return REDES_BTC.get(self.red, ('', '', '', ''))[3]

    @property
    def minutos_para_pagar(self):
        return int(getattr(settings, 'BITCOIN_MINUTOS_PARA_PAGAR', 30))

    @property
    def confirmaciones(self):
        return max(1, int(getattr(settings, 'BITCOIN_CONFIRMACIONES', 1)))

    @property
    def tiempo_confirmacion(self):
        minutos = self.confirmaciones * 10
        return f'unos {minutos} a {minutos * 3} minutos ({self.confirmaciones} confirmación(es))'

    @property
    def aviso_red(self):
        return 'Envía solo por la red Bitcoin (no Lightning ni BEP-20). Si tu exchange cobra comisión, súmala aparte.'

    def _clave_publica(self):
        """HDKey de la zpub, o None si no es válida para la red configurada."""
        zpub = self.zpub
        if self.red not in REDES_BTC or not zpub.startswith(REDES_BTC[self.red][0]):
            return None
        try:
            from embit import bip32
            clave = bip32.HDKey.from_string(zpub)
        except Exception:
            return None
        if clave.is_private:
            return None   # nunca se acepta una clave privada
        return clave

    def disponible(self):
        return self._clave_publica() is not None

    @property
    def huella(self):
        return hashlib.sha256(self.zpub.encode()).hexdigest()[:16]

    def direccion_numero(self, indice):
        from embit import script
        from embit.networks import NETWORKS

        clave = self._clave_publica()
        if clave is None:
            raise ErrorProveedor('La zpub de Bitcoin no es válida.')
        return script.p2wpkh(clave.derive([0, indice])).address(NETWORKS[REDES_BTC[self.red][1]])

    # ------------------------------------------------------------------
    # Precio y monto
    # ------------------------------------------------------------------

    def precio_usd(self):
        """Precio de 1 BTC en dólares (caché de 1 minuto)."""
        clave = f'novapay:btc:precio:{self.red}'
        precio = cache.get(clave)
        if precio is None:
            _, datos = solicitar('GET', f'{REDES_BTC["mainnet"][2]}/v1/prices', timeout=10)
            try:
                precio = Decimal(str(datos['USD']))
            except (KeyError, TypeError, ArithmeticError):
                raise ErrorProveedor('No se pudo leer el precio del Bitcoin.', datos=datos)
            if not (Decimal('1000') <= precio <= Decimal('10000000')):
                raise ErrorProveedor(f'Precio del Bitcoin fuera de rango: {precio}')
            cache.set(clave, precio, 60)
        return precio

    @staticmethod
    def a_btc(monto_usd, precio):
        # 6 decimales (100 satoshis), hacia arriba: nunca se cobra de menos
        return (Decimal(monto_usd) / precio).quantize(Decimal('0.000001'), rounding=ROUND_UP)

    # ------------------------------------------------------------------
    # Dirección única por cobro
    # ------------------------------------------------------------------

    def preparar_cobro(self, transaccion):
        from pagos.models import DireccionBitcoin

        huella = self.huella
        for _ in range(10):
            ultimo = DireccionBitcoin.objects.filter(huella=huella).aggregate(m=Max('indice'))['m']
            indice = 0 if ultimo is None else ultimo + 1
            try:
                with db_transaction.atomic():
                    return DireccionBitcoin.objects.create(
                        huella=huella, indice=indice, direccion=self.direccion_numero(indice),
                        transaccion=transaccion,
                    )
            except IntegrityError:
                continue   # otro cobro tomó ese número al mismo tiempo
        raise ErrorProveedor('No se pudo generar una dirección de Bitcoin. Intenta nuevamente.', publico=True)

    def direccion_de(self, transaccion):
        from pagos.models import DireccionBitcoin
        try:
            return transaccion.direccion_bitcoin.direccion
        except DireccionBitcoin.DoesNotExist:
            return ''

    def contenido_qr(self, transaccion):
        monto = format(transaccion.monto_cobrado.normalize(), 'f')
        return f'bitcoin:{self.direccion_de(transaccion)}?amount={monto}'

    # ------------------------------------------------------------------
    # Lectura de la blockchain
    # ------------------------------------------------------------------

    def _altura(self):
        clave = f'novapay:btc:altura:{self.red}'
        altura = cache.get(clave)
        if altura is None:
            _, datos = solicitar('GET', f'{self.api}/blocks/tip/height', timeout=15)
            try:
                altura = int(datos.get('valor'))
            except (TypeError, ValueError):
                raise ErrorProveedor('No se pudo leer la altura de la red Bitcoin.', datos=datos)
            cache.set(clave, altura, 20)
        return altura

    def recibido(self, direccion, desde, hasta):
        """Lo que llegó a la dirección: ([(satoshis, block_time, txid) confirmados], satoshis en espera)."""
        _, txs = solicitar('GET', f'{self.api}/address/{direccion}/txs', timeout=15)
        if not isinstance(txs, list):
            raise ErrorProveedor('Respuesta inesperada de la API de Bitcoin.', datos={'respuesta': txs})

        altura = None
        confirmados, en_espera = [], 0
        for tx in txs:
            sats = sum(
                int(v.get('value') or 0) for v in tx.get('vout') or []
                if v.get('scriptpubkey_address') == direccion
            )
            if sats <= 0:
                continue
            estado = tx.get('status') or {}
            if not estado.get('confirmed'):
                en_espera += sats
                continue
            momento = int(estado.get('block_time') or 0)
            if momento < desde.timestamp() or momento > hasta.timestamp():
                continue
            if altura is None:
                altura = self._altura()
            if altura - int(estado.get('block_height') or altura) + 1 >= self.confirmaciones:
                confirmados.append((sats, momento, tx.get('txid', '')))
            else:
                en_espera += sats
        return confirmados, en_espera

    def transferencias(self, desde, hasta=None):
        return []   # Bitcoin se consulta por dirección (ver consultar)

    def consultar(self, transaccion, transferencias=None):
        if not self.en_ventana(transaccion):
            return ResultadoPago(estado='anulada', orden_compra=transaccion.orden_compra,
                                 detalle='Fuera de la ventana de pago.')

        direccion = self.direccion_de(transaccion)
        if not direccion:
            return ResultadoPago(estado='anulada', orden_compra=transaccion.orden_compra,
                                 detalle='El cobro no tiene dirección de Bitcoin.')

        inicio, fin = self.ventana(transaccion)
        confirmados, en_espera = self.recibido(direccion, inicio, fin)
        confirmado = sum(c[0] for c in confirmados)
        txids = [c[2] for c in sorted(confirmados, key=lambda c: c[1])]
        esperado = int(transaccion.monto_cobrado * SATOSHIS)
        vencido = timezone.now() > self.vence(transaccion)

        if confirmado >= esperado:
            limite = (self.vence(transaccion) + GRACIA_CONFIRMACION).timestamp()
            a_tiempo = sum(c[0] for c in confirmados if c[1] <= limite)
            if a_tiempo < esperado and not self._revision_aceptada(transaccion):
                return self._a_revision(
                    transaccion,
                    'Bitcoin recibido después del plazo: revisa el precio. Si lo aceptas, '
                    'usa "Marcar como revisada" y se aprobará solo.',
                )
            extra = confirmado - esperado
            return ResultadoPago(
                estado='aprobada',
                monto=transaccion.monto_cobrado,
                orden_compra=transaccion.orden_compra,
                referencia=txids[0],
                tipo_pago=self.tipo_pago,
                detalle=(f'Recibidos {Decimal(confirmado) / SATOSHIS} BTC en {direccion}'
                         + (f' ({extra} satoshis de más)' if extra else ''))[:255],
                datos={'direccion': direccion, 'satoshis': confirmado, 'txids': txids},
            )

        if en_espera:
            return ResultadoPago(estado='pendiente', detalle='Recibimos tu pago: esperando confirmación de la red.')

        if confirmado and vencido:
            # Pagó de menos y ya no queda tiempo: monto distinto, queda en revisión
            return ResultadoPago(
                estado='aprobada',
                monto=(Decimal(confirmado) / SATOSHIS),
                orden_compra=transaccion.orden_compra,
                referencia=txids[0],
                tipo_pago=self.tipo_pago,
                detalle=f'Pago incompleto: {confirmado} de {esperado} satoshis.',
                datos={'direccion': direccion, 'satoshis': confirmado, 'txids': txids},
            )

        if confirmado:
            return ResultadoPago(estado='pendiente', detalle='Recibimos un pago parcial: falta completar el monto.')

        if vencido:
            return ResultadoPago(estado='anulada', orden_compra=transaccion.orden_compra,
                                 detalle='Venció el plazo sin recibir el pago.')
        return ResultadoPago(estado='pendiente', detalle='Esperando el pago.')

    @staticmethod
    def _revision_aceptada(transaccion):
        """El pago tardío ya se mandó a revisión y el administrador lo liberó: se acepta."""
        from pagos.models import EventoPago
        return not transaccion.requiere_revision and EventoPago.objects.filter(
            transaccion=transaccion, tipo='bitcoin_revision',
        ).exists()

    def _a_revision(self, transaccion, motivo):
        from pagos.models import Transaccion
        from pagos.servicios import registrar_evento

        marcadas = Transaccion.objects.filter(pk=transaccion.pk, requiere_revision=False).update(
            requiere_revision=True, detalle_estado=motivo[:255],
        )
        if marcadas:
            registrar_evento('bitcoin_revision', transaccion, datos={
                'motivo': motivo, 'direccion': self.direccion_de(transaccion),
            })
        return ResultadoPago(estado='pendiente', detalle=motivo)

    def verificar_credenciales(self):
        direccion = self.direccion_numero(0)
        precio = self.precio_usd()
        altura = self._altura()
        return (
            f'zpub válida (primera dirección {direccion[:10]}…{direccion[-4:]}); '
            f'red {self.red} en el bloque {altura}; 1 BTC = {precio} USD'
        )

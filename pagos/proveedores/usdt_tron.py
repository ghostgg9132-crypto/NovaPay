"""USDT por la red TRON (TRC-20) directo a la billetera de la empresa.

NovaPay solo conoce la DIRECCIÓN PÚBLICA de la billetera: nunca guarda llaves
privadas ni puede mover fondos. Cada cobro recibe un monto único (por ejemplo
10.004217 USDT), reservado en la base de datos para que ningún otro cobro lo
use durante RESERVA_DIAS. NovaPay reconoce el pago leyendo las transferencias
confirmadas que llegan a la billetera (API pública TronGrid), y solo acepta
transferencias hechas dentro de la ventana de tiempo de ese cobro.
"""
import secrets
import urllib.parse
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction as db_transaction
from django.urls import reverse
from django.utils import timezone

from .base import (
    ErrorProveedor, InicioPago, Proveedor, ResultadoPago,
    ResultadoReembolso, solicitar,
)

REDES = {
    'mainnet': 'https://api.trongrid.io',
    'nile': 'https://nile.trongrid.io',
    'shasta': 'https://api.shasta.trongrid.io',
}

# Contrato oficial de USDT (Tether) en la red principal de TRON: en mainnet no se puede cambiar
CONTRATO_USDT_MAINNET = 'TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t'

DECIMALES = 6

# Un pago que llega después del plazo se acepta durante esta ventana extra
VENTANA_TARDIA = timedelta(days=2)

# Un monto queda reservado bastante más que la ventana total, para que nunca se cruce
RESERVA_DIAS = 7

# La fracción única va de 0,000001 a 0,049999 USDT (49.999 montos por precio base)
FRACCION_MAXIMA = 49_999

MAX_PAGINAS = 10


def _ms(fecha):
    return int(fecha.timestamp() * 1000)


class UsdtTron(Proveedor):
    clave = 'usdt_tron'
    nombre = 'USDT (red TRON · TRC-20)'
    descripcion = 'Transfiere USDT desde cualquier billetera o exchange por la red TRON.'
    metodo = 'criptomoneda'
    moneda_cobro = 'USDT'

    @property
    def red(self):
        return getattr(settings, 'USDT_TRON_RED', 'mainnet')

    @property
    def es_prueba(self):
        return self.red != 'mainnet'

    @property
    def direccion(self):
        return getattr(settings, 'USDT_TRON_DIRECCION', '')

    @property
    def contrato(self):
        if self.red == 'mainnet':
            return CONTRATO_USDT_MAINNET
        return getattr(settings, 'USDT_TRON_CONTRATO', '')

    @property
    def minutos_para_pagar(self):
        return int(getattr(settings, 'USDT_MINUTOS_PARA_PAGAR', 60))

    def disponible(self):
        direccion = self.direccion
        return (
            self.red in REDES
            and bool(self.contrato)
            and len(direccion) == 34 and direccion.startswith('T')
        )

    # ------------------------------------------------------------------
    # Ventanas de tiempo
    # ------------------------------------------------------------------

    def vence(self, transaccion):
        return transaccion.creado + timedelta(minutes=self.minutos_para_pagar)

    def ventana(self, transaccion):
        """Intervalo en que una transferencia puede corresponder a este cobro."""
        return (
            transaccion.creado - timedelta(minutes=5),
            self.vence(transaccion) + VENTANA_TARDIA,
        )

    def en_ventana(self, transaccion, ahora=None):
        return (ahora or timezone.now()) <= self.ventana(transaccion)[1]

    # ------------------------------------------------------------------
    # Monto único reservado en la base de datos
    # ------------------------------------------------------------------

    def reservar_monto(self, transaccion):
        """Asigna a la transacción un monto base + fracción única y lo reserva."""
        from pagos.models import ReservaMontoUsdt

        ReservaMontoUsdt.objects.filter(expira__lt=timezone.now()).delete()
        base = transaccion.monto_cobrado
        expira = timezone.now() + timedelta(days=RESERVA_DIAS)

        for _ in range(60):
            monto = (base + Decimal(secrets.randbelow(FRACCION_MAXIMA) + 1) / Decimal(10 ** DECIMALES)).quantize(
                Decimal('0.000001')
            )
            try:
                with db_transaction.atomic():
                    ReservaMontoUsdt.objects.create(monto=monto, transaccion=transaccion, expira=expira)
            except IntegrityError:
                continue  # otro cobro ya tiene ese monto: se prueba otro
            transaccion.monto_cobrado = monto
            transaccion.save(update_fields=['monto_cobrado'])
            return monto

        raise ErrorProveedor('No hay montos disponibles en este momento. Intenta en unos minutos.')

    # ------------------------------------------------------------------
    # Proveedor
    # ------------------------------------------------------------------

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        url = reverse('pago_usdt', args=[transaccion.codigo])
        return InicioPago(url=url, token=f'TRON-{transaccion.orden_compra}', datos={
            'direccion': self.direccion,
            'monto': str(transaccion.monto_cobrado),
            'red': self.red,
        })

    def transferencias(self, desde, hasta=None):
        """Transferencias confirmadas de USDT a la billetera. Se cachean 10 s para cuidar la cuota."""
        hasta = hasta or timezone.now()
        clave_cache = f'novapay:tron:{self.direccion}:{_ms(desde) // 60000}:{_ms(hasta) // 10000}'
        guardado = cache.get(clave_cache)
        if guardado is not None:
            return guardado

        headers = {}
        clave_api = getattr(settings, 'TRONGRID_API_KEY', '')
        if clave_api:
            headers['TRON-PRO-API-KEY'] = clave_api

        resultado = []
        fingerprint = None
        for _ in range(MAX_PAGINAS):
            parametros = {
                'only_confirmed': 'true',
                'only_to': 'true',
                'limit': 200,
                'contract_address': self.contrato,
                'min_timestamp': _ms(desde),
                'max_timestamp': _ms(hasta),
                'order_by': 'block_timestamp,asc',
            }
            if fingerprint:
                parametros['fingerprint'] = fingerprint
            url = (
                f'{REDES[self.red]}/v1/accounts/{self.direccion}/transactions/trc20?'
                f'{urllib.parse.urlencode(parametros)}'
            )
            _, datos = solicitar('GET', url, headers)
            if datos.get('success') is False:
                raise ErrorProveedor('TronGrid no respondió correctamente.', datos=datos)

            for t in datos.get('data') or []:
                normalizada = self._normalizar(t)
                if normalizada:
                    resultado.append(normalizada)

            fingerprint = (datos.get('meta') or {}).get('fingerprint')
            if not fingerprint:
                break

        cache.set(clave_cache, resultado, 10)
        return resultado

    def _normalizar(self, t):
        """Deja solo transferencias reales de USDT hacia nuestra billetera (descarta las de 0)."""
        token = t.get('token_info') or {}
        if (
            t.get('to') != self.direccion
            or token.get('address') != self.contrato
            or t.get('type', 'Transfer') != 'Transfer'
            or not t.get('transaction_id')
        ):
            return None
        try:
            decimales = int(token.get('decimals', DECIMALES))
            monto = Decimal(str(t.get('value', '0'))) / Decimal(10 ** decimales)
        except Exception:
            return None
        if monto <= 0:
            return None
        return {
            'txid': t['transaction_id'],
            'monto': monto,
            'desde': t.get('from', ''),
            'timestamp': int(t.get('block_timestamp') or 0),
        }

    def buscar_pago(self, transaccion, transferencias):
        """Transferencia que paga este cobro: monto exacto, dentro de su ventana y no usada antes."""
        from pagos.models import Transaccion

        inicio, fin = self.ventana(transaccion)
        for t in transferencias:
            if t['monto'] != transaccion.monto_cobrado:
                continue
            if not (_ms(inicio) <= t['timestamp'] <= _ms(fin)):
                continue
            if Transaccion.objects.filter(
                proveedor=self.clave, referencia_proveedor=t['txid']
            ).exclude(pk=transaccion.pk).exists():
                continue
            return t
        return None

    def consultar(self, transaccion, transferencias=None):
        if not self.en_ventana(transaccion):
            return ResultadoPago(estado='anulada', orden_compra=transaccion.orden_compra,
                                 detalle='Fuera de la ventana de pago.')

        if transferencias is None:
            inicio, fin = self.ventana(transaccion)
            transferencias = self.transferencias(inicio, min(fin, timezone.now()))

        t = self.buscar_pago(transaccion, transferencias)
        if t:
            return ResultadoPago(
                estado='aprobada',
                monto=transaccion.monto_cobrado,
                orden_compra=transaccion.orden_compra,
                referencia=t['txid'],
                tipo_pago='USDT TRC-20',
                detalle=f'Transferencia confirmada desde {t["desde"]}'[:255],
                datos={'txid': t['txid'], 'desde': t['desde'], 'monto': str(t['monto'])},
            )

        if timezone.now() > self.vence(transaccion):
            return ResultadoPago(
                estado='anulada',
                orden_compra=transaccion.orden_compra,
                detalle='Venció el plazo sin recibir la transferencia.',
            )
        return ResultadoPago(estado='pendiente', detalle='Esperando la transferencia.')

    def reembolsar(self, transaccion, monto):
        # NovaPay no tiene las llaves de la billetera: la devolución se hace a mano
        return ResultadoReembolso(
            False,
            'Reembolso manual: envía el USDT desde la billetera de la empresa y confírmalo en el admin',
            {'monto': str(monto), 'transaccion_origen': transaccion.referencia_proveedor},
            pendiente=True,
        )

    def verificar_credenciales(self):
        self.transferencias(timezone.now() - timedelta(minutes=1))
        return f'billetera {self.direccion[:6]}…{self.direccion[-4:]} consultada en {self.red}'

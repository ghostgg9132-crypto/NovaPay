"""Base común de los cobros en cripto directo a una billetera de la empresa.

NovaPay nunca tiene llaves privadas: solo conoce datos públicos (direcciones o
la clave pública extendida de Bitcoin) y reconoce cada pago leyendo la
blockchain. Por eso no puede mover fondos y los reembolsos se hacen a mano.

Hay dos formas de identificar un pago:
  * Monedas estables (USDT/USDC): una sola dirección y un MONTO ÚNICO por cobro
    (por ejemplo 20.004217), reservado en la base de datos.
  * Bitcoin: una DIRECCIÓN ÚNICA por cobro (ver bitcoin.py).
"""
import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction as db_transaction
from django.urls import reverse
from django.utils import timezone

from .base import ErrorProveedor, InicioPago, Proveedor, ResultadoPago, ResultadoReembolso

DECIMALES = 6

# Un pago que llega después del plazo se acepta durante esta ventana extra
VENTANA_TARDIA = timedelta(days=2)

# Un monto queda reservado bastante más que la ventana total, para que nunca se cruce
RESERVA_DIAS = 7

# La fracción única va de 0,000001 a 0,049999 (49.999 montos por precio base)
FRACCION_MAXIMA = 49_999


def ms(fecha):
    return int(fecha.timestamp() * 1000)


class BilleteraPropia(Proveedor):
    """Cobro a una billetera de la empresa reconocido leyendo la blockchain."""

    billetera_propia = True
    metodo = 'criptomoneda'
    es_prueba = False

    # Si es True, una sola lectura de la billetera sirve para todos los cobros abiertos
    lectura_unica = True

    # Tipo de evento que registra una transferencia que no calza con ningún cobro
    evento_sin_cobro = 'cripto_sin_cobro'

    # Textos para la página de pago
    red_nombre = ''
    aviso_red = ''
    tiempo_confirmacion = 'de 1 a 3 minutos'
    explorador_tx = ''          # URL con {txid}

    @property
    def minutos_para_pagar(self):
        return int(getattr(settings, 'USDT_MINUTOS_PARA_PAGAR', 60))

    def direccion_de(self, transaccion):
        """Dirección a la que debe pagar este cobro."""
        return self.direccion

    def contenido_qr(self, transaccion):
        return self.direccion_de(transaccion)

    def url_tx(self, txid):
        return self.explorador_tx.format(txid=txid) if self.explorador_tx and txid else ''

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
    # Monto único reservado en la base de datos (monedas estables)
    # ------------------------------------------------------------------

    def preparar_cobro(self, transaccion):
        """Se llama al crear el cobro, dentro de la transacción de base de datos."""
        return self.reservar_monto(transaccion)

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

        raise ErrorProveedor('No hay montos disponibles en este momento. Intenta en unos minutos.', publico=True)

    # ------------------------------------------------------------------
    # Proveedor
    # ------------------------------------------------------------------

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        url = reverse('pago_usdt', args=[transaccion.codigo])
        return InicioPago(url=url, token=f'{self.clave.upper()}-{transaccion.orden_compra}', datos={
            'direccion': self.direccion_de(transaccion),
            'monto': str(transaccion.monto_cobrado),
            'moneda': self.moneda_cobro,
            'red': self.red_nombre,
        })

    def transferencias(self, desde, hasta=None):
        """Lista de {'txid', 'monto', 'desde', 'timestamp' (ms)} confirmadas hacia la billetera."""
        raise NotImplementedError

    def buscar_pago(self, transaccion, transferencias):
        """Transferencia que paga este cobro: monto exacto, dentro de su ventana y no usada antes."""
        from pagos.models import Transaccion

        inicio, fin = self.ventana(transaccion)
        for t in transferencias:
            if t['monto'] != transaccion.monto_cobrado:
                continue
            if not (ms(inicio) <= t['timestamp'] <= ms(fin)):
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
                tipo_pago=self.tipo_pago,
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

    @property
    def tipo_pago(self):
        return f'{self.moneda_cobro} {self.red_nombre}'[:50]

    def reembolsar(self, transaccion, monto):
        # NovaPay no tiene las llaves de la billetera: la devolución se hace a mano
        return ResultadoReembolso(
            False,
            f'Reembolso manual: envía el {self.moneda_cobro} desde la billetera de la empresa '
            'y confírmalo en el admin',
            {'monto': str(monto), 'transaccion_origen': transaccion.referencia_proveedor},
            pendiente=True,
        )

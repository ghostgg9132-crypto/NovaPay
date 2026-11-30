import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone


def calcular_comision(monto, porcentaje):
    """Devuelve la comisión de NovaPay redondeada a 2 decimales."""
    return (
        Decimal(monto) * Decimal(porcentaje) / Decimal('100')
    ).quantize(Decimal('0.01'))


def comision_por_defecto():
    return Decimal(str(getattr(settings, 'NOVAPAY_COMISION_PORCENTAJE', '20.00')))


def comision_texto():
    """El porcentaje para mostrar: 20.00 → «20», 3.50 → «3.5».

    Solo se quitan ceros DESPUÉS del punto decimal: «20» nunca debe quedar en «2».
    """
    texto = f'{comision_por_defecto():f}'
    if '.' in texto:
        texto = texto.rstrip('0').rstrip('.')
    return texto


class EnlacePago(models.Model):

    class Monedas(models.TextChoices):
        CLP = 'CLP', 'Pesos chilenos'
        USD = 'USD', 'Dólares estadounidenses'

    class Estados(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente'
        PAGADO = 'pagado', 'Pagado'
        CANCELADO = 'cancelado', 'Cancelado'
        EXPIRADO = 'expirado', 'Expirado'

    comercio = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='enlaces_pago'
    )

    codigo = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    descripcion = models.CharField(
        max_length=200,
        verbose_name='Descripción del cobro'
    )

    monto = models.DecimalField(max_digits=14, decimal_places=2)

    moneda = models.CharField(
        max_length=3,
        choices=Monedas.choices,
        default=Monedas.CLP
    )

    porcentaje_comision = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=comision_por_defecto
    )

    estado = models.CharField(
        max_length=12,
        choices=Estados.choices,
        default=Estados.PENDIENTE
    )

    expira = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Fecha de expiración'
    )

    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Enlace de pago'
        verbose_name_plural = 'Enlaces de pago'

    @property
    def comision_objetivo(self):
        return calcular_comision(self.monto, self.porcentaje_comision)

    @property
    def puede_cancelarse(self):
        return self.estado == self.Estados.PENDIENTE

    @property
    def monto_comercio_objetivo(self):
        return self.monto - self.comision_objetivo

    @property
    def vencido(self):
        return self.expira is not None and self.expira <= timezone.now()

    def actualizar_expiracion(self):
        """Marca el enlace como expirado si ya pasó su fecha. Devuelve True si cambió."""
        if self.estado == self.Estados.PENDIENTE and self.vencido:
            EnlacePago.objects.filter(
                pk=self.pk, estado=self.Estados.PENDIENTE
            ).update(estado=self.Estados.EXPIRADO)
            self.estado = self.Estados.EXPIRADO
            return True
        return False

    @property
    def disponible_para_pago(self):
        return self.estado == self.Estados.PENDIENTE and not self.vencido

    def __str__(self):
        return f'{self.descripcion} - {self.monto} {self.moneda}'


class Transaccion(models.Model):
    """Un intento de pago de un enlace a través de un proveedor."""

    class Estados(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente'
        APROBADA = 'aprobada', 'Aprobada'
        RECHAZADA = 'rechazada', 'Rechazada'
        ANULADA = 'anulada', 'Anulada'
        REEMBOLSADA = 'reembolsada', 'Reembolsada'

    class Metodos(models.TextChoices):
        TARJETA = 'tarjeta', 'Tarjeta'
        TRANSFERENCIA = 'transferencia', 'Transferencia bancaria'
        CRIPTOMONEDA = 'criptomoneda', 'Criptomoneda'
        OTRO = 'otro', 'Otro'

    # Estados desde los que ya no se puede volver a pendiente
    ESTADOS_FINALES = {
        Estados.APROBADA, Estados.RECHAZADA, Estados.ANULADA, Estados.REEMBOLSADA
    }

    enlace = models.ForeignKey(
        EnlacePago,
        on_delete=models.PROTECT,
        related_name='transacciones'
    )

    codigo = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    monto = models.DecimalField(
        max_digits=14,
        decimal_places=2
    )

    moneda = models.CharField(
        max_length=3,
        choices=EnlacePago.Monedas.choices
    )

    porcentaje_comision = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('20.00')
    )

    comision = models.DecimalField(
        max_digits=14,
        decimal_places=2
    )

    monto_comercio = models.DecimalField(
        max_digits=14,
        decimal_places=2
    )

    # Lo que efectivamente se le cobra al pagador, en la moneda del proveedor
    monto_cobrado = models.DecimalField(
        max_digits=20,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name='Monto cobrado'
    )

    moneda_cobro = models.CharField(
        max_length=5,
        default='CLP',
        verbose_name='Moneda cobrada'
    )

    tasa_cambio = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        null=True,
        blank=True,
        verbose_name='Dólar usado (CLP por USD)'
    )

    metodo = models.CharField(
        max_length=20,
        choices=Metodos.choices,
        default=Metodos.OTRO
    )

    estado = models.CharField(
        max_length=15,
        choices=Estados.choices,
        default=Estados.PENDIENTE
    )

    proveedor = models.CharField(
        max_length=100,
        blank=True
    )

    # Orden de compra que se envía al proveedor (única y corta)
    orden_compra = models.CharField(
        max_length=26,
        unique=True,
        null=True,
        blank=True
    )

    # Token o id de preferencia que entrega el proveedor al crear el pago
    token_proveedor = models.CharField(
        max_length=200,
        blank=True,
        db_index=True
    )

    # Id definitivo del pago en el proveedor (flowOrder, payment id, etc.)
    referencia_proveedor = models.CharField(
        max_length=150,
        blank=True
    )

    codigo_autorizacion = models.CharField(max_length=50, blank=True)

    ultimos_digitos = models.CharField(max_length=4, blank=True)

    tipo_pago = models.CharField(max_length=50, blank=True)

    cuotas = models.PositiveSmallIntegerField(null=True, blank=True)

    email_pagador = models.EmailField(blank=True)

    detalle_estado = models.CharField(max_length=255, blank=True)

    # Algo no cuadró (monto, duplicado, reembolso sin respuesta): no se liquida hasta revisarlo
    requiere_revision = models.BooleanField(default=False)

    reembolso_en_proceso = models.BooleanField(default=False)

    # Hecho con credenciales de prueba: nunca se liquida
    es_prueba = models.BooleanField(default=False)

    # Split de Pagos de Mercado Pago: id de la cuenta del comercio que recibió el dinero.
    # Si tiene valor, el pago ya llegó directo al comercio y NovaPay solo recibió su comisión.
    mp_vendedor_id = models.CharField(max_length=30, blank=True, default='')

    autorizado = models.DateTimeField(null=True, blank=True)

    creado = models.DateTimeField(auto_now_add=True)

    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Transacción'
        verbose_name_plural = 'Transacciones'
        constraints = [
            # Un mismo pago del proveedor (txid, payment id, etc.) nunca puede aprobar dos cobros
            models.UniqueConstraint(
                fields=['proveedor', 'referencia_proveedor'],
                condition=~models.Q(referencia_proveedor=''),
                name='referencia_unica_por_proveedor',
            ),
        ]

    def save(self, *args, **kwargs):
        # Al crearla, hereda moneda, monto y comisión del enlace si no se indicaron
        if self._state.adding and self.enlace_id:
            if not self.moneda:
                self.moneda = self.enlace.moneda
            if self.monto is None:
                self.monto = self.enlace.monto
            if self.porcentaje_comision is None:
                self.porcentaje_comision = self.enlace.porcentaje_comision

        # La comisión y el neto siempre se calculan, nunca se escriben a mano
        self.comision = calcular_comision(self.monto, self.porcentaje_comision)
        self.monto_comercio = self.monto - self.comision

        if 'update_fields' in kwargs and kwargs['update_fields'] is not None:
            kwargs['update_fields'] = set(kwargs['update_fields']) | {
                'comision', 'monto_comercio', 'actualizado'
            }

        with transaction.atomic():
            super().save(*args, **kwargs)

            # Una transacción aprobada deja el cobro como pagado
            if (
                self.estado == self.Estados.APROBADA
                and self.enlace.estado == EnlacePago.Estados.PENDIENTE
            ):
                EnlacePago.objects.filter(pk=self.enlace_id).update(
                    estado=EnlacePago.Estados.PAGADO
                )
                self.enlace.estado = EnlacePago.Estados.PAGADO

    MOTIVOS_RECHAZO = {
        'cc_rejected_high_risk': 'Mercado Pago rechazó el pago por su sistema de seguridad. Prueba con otra tarjeta, con tu saldo de Mercado Pago o con otro medio de pago.',
        'cc_rejected_blacklist': 'Mercado Pago no pudo procesar este pago por seguridad. Usa otro medio de pago.',
        'cc_rejected_other_reason': 'El banco emisor rechazó el pago. Usa otra tarjeta o comunícate con tu banco.',
        'cc_rejected_insufficient_amount': 'La tarjeta no tiene saldo o cupo suficiente.',
        'cc_rejected_call_for_authorize': 'Debes autorizar el pago con tu banco antes de reintentar.',
        'cc_rejected_card_disabled': 'La tarjeta no está activa. Actívala con tu banco o usa otra.',
        'cc_rejected_duplicated_payment': 'Ya hiciste un pago por este mismo valor. Si necesitas pagar de nuevo, usa otra tarjeta.',
        'cc_rejected_bad_filled_card_number': 'Revisa el número de la tarjeta.',
        'cc_rejected_bad_filled_date': 'Revisa la fecha de vencimiento de la tarjeta.',
        'cc_rejected_bad_filled_security_code': 'Revisa el código de seguridad (CVV) de la tarjeta.',
        'cc_rejected_bad_filled_other': 'Revisa los datos de la tarjeta.',
        'cc_rejected_max_attempts': 'Llegaste al límite de intentos. Usa otra tarjeta u otro medio de pago.',
        'cc_rejected_invalid_installments': 'La tarjeta no acepta esa cantidad de cuotas.',
    }

    @property
    def motivo_rechazo(self):
        """Explicación para el pagador según el status_detail del proveedor."""
        if self.estado != self.Estados.RECHAZADA:
            return ''
        for codigo, texto in self.MOTIVOS_RECHAZO.items():
            if codigo in (self.detalle_estado or ''):
                return texto
        return ''

    @property
    def cobro_directo(self):
        return bool(self.mp_vendedor_id)

    @property
    def es_billetera_propia(self):
        """Cripto a la billetera de la empresa (USDT, USDC, Bitcoin): se paga en la página de NovaPay."""
        from .proveedores import claves_billetera_propia
        return self.proveedor in claves_billetera_propia()

    @property
    def nombre_proveedor(self):
        """Nombre del medio de pago para mostrar (nunca la clave interna)."""
        from .proveedores import obtener_cualquiera
        proveedor = obtener_cualquiera(self.proveedor)
        if proveedor is not None:
            return proveedor.nombre
        return self.get_metodo_display() if self.metodo else ''

    @property
    def url_explorador(self):
        """Enlace a la transacción en el explorador de la blockchain, si corresponde."""
        from .proveedores import obtener_cualquiera
        proveedor = obtener_cualquiera(self.proveedor)
        if proveedor is None or not hasattr(proveedor, 'url_tx'):
            return ''
        return proveedor.url_tx(self.referencia_proveedor)

    @property
    def monto_cobrado_texto(self):
        if self.monto_cobrado is None:
            return ''
        if self.moneda_cobro == 'CLP':
            return f'${int(self.monto_cobrado):,} CLP'.replace(',', '.')
        texto = format(self.monto_cobrado.normalize(), 'f')
        return f'{texto} {self.moneda_cobro}'

    @property
    def es_final(self):
        return self.estado in self.ESTADOS_FINALES

    @property
    def puede_reembolsarse(self):
        # Si ya se incluyó en una liquidación, primero hay que anularla
        return self.estado == self.Estados.APROBADA and not self.reembolso_en_proceso and not self.liquidaciones.exclude(
            estado=Liquidacion.Estados.ANULADA
        ).exists()

    def __str__(self):
        return f'Transacción {self.codigo} - {self.get_estado_display()}'


class ReservaMontoUsdt(models.Model):
    """Monto USDT único reservado para un cobro a la billetera propia."""

    monto = models.DecimalField(max_digits=20, decimal_places=6, unique=True)

    transaccion = models.OneToOneField(
        Transaccion,
        on_delete=models.CASCADE,
        related_name='reserva_usdt'
    )

    expira = models.DateTimeField(db_index=True)

    class Meta:
        verbose_name = 'Reserva de monto USDT'
        verbose_name_plural = 'Reservas de montos USDT'

    def __str__(self):
        return f'{self.monto} USDT'


class DireccionBitcoin(models.Model):
    """Dirección de Bitcoin generada desde la zpub de la empresa para un solo cobro."""

    # Identifica la zpub (sha256 truncado): si se cambia la billetera, la numeración parte de nuevo
    huella = models.CharField(max_length=16)

    indice = models.PositiveIntegerField()

    direccion = models.CharField(max_length=100, unique=True)

    transaccion = models.OneToOneField(
        Transaccion,
        on_delete=models.PROTECT,
        related_name='direccion_bitcoin'
    )

    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Dirección de Bitcoin'
        verbose_name_plural = 'Direcciones de Bitcoin'
        constraints = [
            models.UniqueConstraint(fields=['huella', 'indice'], name='indice_unico_por_billetera'),
        ]

    def __str__(self):
        return f'{self.direccion} (#{self.indice})'


class EventoPago(models.Model):
    """Registro de auditoría de todo lo que pasa con un pago."""

    transaccion = models.ForeignKey(
        Transaccion,
        on_delete=models.CASCADE,
        related_name='eventos',
        null=True,
        blank=True
    )

    proveedor = models.CharField(max_length=30, blank=True)

    tipo = models.CharField(max_length=40)

    datos = models.JSONField(default=dict, blank=True)

    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-creado']
        verbose_name = 'Evento de pago'
        verbose_name_plural = 'Eventos de pago'

    # Texto para el comercio: los nombres internos de los eventos no se muestran en el sitio
    DESCRIPCIONES = {
        'inicio': 'Se inició el pago',
        'inicio_fallido': 'El medio de pago no respondió',
        'resultado_retorno': 'El cliente volvió del medio de pago',
        'resultado_webhook': 'El medio de pago avisó el resultado',
        'resultado_conciliacion': 'Revisión automática del pago',
        'resultado_admin': 'Revisión de NovaPay',
        'resultado_pagina': 'El cliente verificó el pago',
        'reembolso_sin_respuesta': 'Reembolso en revisión',
        'bitcoin_revision': 'Pago enviado a revisión',
    }

    @property
    def descripcion(self):
        if self.tipo in self.DESCRIPCIONES:
            return self.DESCRIPCIONES[self.tipo]
        if self.tipo.startswith('resultado_'):
            return 'Actualización del estado del pago'
        if self.tipo.startswith('reembolso'):
            return 'Reembolso'
        return 'Actualización del pago'

    def __str__(self):
        # Hora de Chile (la base guarda UTC)
        return f'{self.tipo} ({self.proveedor}) {timezone.localtime(self.creado):%d/%m/%Y %H:%M}'


class Liquidacion(models.Model):
    """Dinero que NovaPay le transfiere al comercio por sus cobros aprobados."""

    class Estados(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente de transferir'
        PAGADA = 'pagada', 'Transferida'
        ANULADA = 'anulada', 'Anulada'

    comercio = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='liquidaciones'
    )

    codigo = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    moneda = models.CharField(max_length=3, choices=EnlacePago.Monedas.choices)

    monto = models.DecimalField(max_digits=14, decimal_places=2)

    transacciones = models.ManyToManyField(
        Transaccion,
        related_name='liquidaciones'
    )

    estado = models.CharField(
        max_length=12,
        choices=Estados.choices,
        default=Estados.PENDIENTE
    )

    referencia_transferencia = models.CharField(max_length=150, blank=True)

    # Copia de la cuenta de destino al momento de liquidar (no cambia si el comercio la edita después)
    datos_abono = models.TextField(blank=True)

    creado = models.DateTimeField(auto_now_add=True)

    pagada_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-creado']
        verbose_name = 'Liquidación'
        verbose_name_plural = 'Liquidaciones'

    def __str__(self):
        return f'Liquidación {self.monto} {self.moneda} - {self.comercio}'


class CuentaMercadoPago(models.Model):
    """Cuenta de Mercado Pago de un comercio, conectada por OAuth (Split de Pagos 1:1).

    Los tokens se guardan cifrados (ver pagos.mp_marketplace).
    """
    comercio = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='cuenta_mercadopago'
    )
    mp_user_id = models.CharField(max_length=30, unique=True)
    apodo = models.CharField(max_length=150, blank=True)
    access_token = models.TextField()
    refresh_token = models.TextField()
    public_key = models.CharField(max_length=100, blank=True)
    expira = models.DateTimeField()
    activa = models.BooleanField(default=True)
    error = models.CharField(max_length=255, blank=True)
    conectada = models.DateTimeField(auto_now_add=True)
    actualizada = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Cuenta Mercado Pago de comercio'
        verbose_name_plural = 'Cuentas Mercado Pago de comercios'

    def __str__(self):
        return f'{self.comercio} → MP {self.mp_user_id}'

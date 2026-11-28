from django.db import models
from django.conf import settings


class ConexionProveedor(models.Model):

    class Proveedores(models.TextChoices):
        MERCADO_PAGO = 'mercado_pago', 'Mercado Pago'
        TENPO = 'tenpo', 'Tenpo'
        FLOW = 'flow', 'Flow'
        OTRO = 'otro', 'Otro proveedor'

    class Estados(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente'
        CONECTADO = 'conectado', 'Conectado'
        DESCONECTADO = 'desconectado', 'Desconectado'

    comercio = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='conexiones_pago'
    )

    proveedor = models.CharField(
        max_length=30,
        choices=Proveedores.choices
    )

    estado = models.CharField(
        max_length=20,
        choices=Estados.choices,
        default=Estados.PENDIENTE
    )

    cuenta_identificador = models.CharField(
        max_length=150,
        blank=True
    )

    fecha_conexion = models.DateTimeField(
        auto_now_add=True
    )

    fecha_actualizacion = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        unique_together = ('comercio', 'proveedor')
        verbose_name = 'Conexión de proveedor'
        verbose_name_plural = 'Conexiones de proveedores'

    def __str__(self):
        return f'{self.comercio.email} - {self.get_proveedor_display()}'
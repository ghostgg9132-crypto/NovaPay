from django.conf import settings
from django.contrib import admin, messages
from django.utils import timezone

from . import servicios
from .models import CuentaMercadoPago, DireccionBitcoin, EnlacePago, EventoPago, Liquidacion, Transaccion

# Textos del administrador de Django con la marca de NovaPay
admin.site.site_header = 'NovaPay'
admin.site.site_title = 'NovaPay'
admin.site.index_title = 'Panel de administrador'

# El inicio del administrador muestra el mismo tablero de seguimiento que el panel de operación
_indice_original = admin.site.index


def _indice_con_tablero(request, extra_context=None):
    from usuarios.tablero import datos_tablero, tareas_registros
    from django.urls import reverse
    contexto = datos_tablero()
    tareas = tareas_registros()
    contexto.update({
        'tareas_registros': tareas,
        'tareas_registros_total': sum(t['cantidad'] for t in tareas),
        'enlace_por_aprobar': reverse('admin:usuarios_usuario_changelist') + '?aprobado__exact=0&rol__exact=comercio',
        'comision_porcentaje': settings.NOVAPAY_COMISION_PORCENTAJE.rstrip('0').rstrip('.'),
    })
    contexto.update(extra_context or {})
    return _indice_original(request, extra_context=contexto)


admin.site.index = _indice_con_tablero


@admin.register(EnlacePago)
class EnlacePagoAdmin(admin.ModelAdmin):

    list_display = (
        'descripcion',
        'comercio',
        'monto',
        'moneda',
        'porcentaje_comision',
        'estado',
        'expira',
        'creado',
    )

    list_filter = (
        'estado',
        'moneda',
        'creado',
    )

    search_fields = (
        'descripcion',
        'comercio__email',
        'codigo',
    )

    readonly_fields = (
        'codigo',
        'creado',
    )


class EventoPagoInline(admin.TabularInline):
    model = EventoPago
    extra = 0
    can_delete = False
    readonly_fields = ('tipo', 'proveedor', 'datos', 'creado')

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Transaccion)
class TransaccionAdmin(admin.ModelAdmin):

    list_display = (
        'orden_compra',
        'enlace',
        'monto',
        'moneda',
        'monto_cobrado',
        'comision',
        'proveedor',
        'estado',
        'requiere_revision',
        'creado',
    )

    list_filter = (
        'estado',
        'proveedor',
        'requiere_revision',
        'moneda',
        'creado',
    )

    search_fields = (
        'codigo',
        'orden_compra',
        'referencia_proveedor',
        'token_proveedor',
        'enlace__descripcion',
        'enlace__comercio__email',
        'email_pagador',
    )

    # Los datos de un pago real no se editan a mano: solo se consultan
    readonly_fields = [f.name for f in Transaccion._meta.fields]

    inlines = [EventoPagoInline]

    actions = ['consultar_en_proveedor', 'marcar_revisada', 'confirmar_reembolso']

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description='Consultar estado en el proveedor')
    def consultar_en_proveedor(self, request, queryset):
        from . import proveedores
        for transaccion in queryset:
            proveedor = proveedores.obtener_cualquiera(transaccion.proveedor)
            if proveedor is None:
                continue
            try:
                resultado = proveedor.consultar(transaccion)
            except proveedores.ErrorProveedor as exc:
                self.message_user(request, f'{transaccion.orden_compra}: {exc}', messages.ERROR)
                continue
            servicios.aplicar_resultado(transaccion.pk, resultado, 'admin')
        self.message_user(request, 'Consulta terminada.')

    @admin.action(description='Marcar como revisada (vuelve a ser liquidable si está aprobada)')
    def marcar_revisada(self, request, queryset):
        bloqueadas = 0
        for t in queryset.filter(requiere_revision=True):
            duplicado = t.estado == Transaccion.Estados.APROBADA and t.enlace.transacciones.filter(
                estado=Transaccion.Estados.APROBADA
            ).exclude(pk=t.pk).exists()
            if duplicado or t.reembolso_en_proceso:
                bloqueadas += 1
                continue
            Transaccion.objects.filter(pk=t.pk).update(requiere_revision=False)
        if bloqueadas:
            self.message_user(
                request,
                f'{bloqueadas} pago(s) duplicados o con reembolso en curso no se liberaron: '
                'reembólsalos o confirma el reembolso primero.',
                messages.WARNING,
            )

    @admin.action(description='Confirmar reembolso (ya verificado en el panel del proveedor)')
    def confirmar_reembolso(self, request, queryset):
        n = 0
        for t in queryset.filter(estado=Transaccion.Estados.APROBADA, reembolso_en_proceso=True):
            servicios.confirmar_reembolso(t.pk, 'Reembolso confirmado manualmente en el admin.')
            n += 1
        self.message_user(request, f'{n} reembolso(s) confirmados.')


@admin.register(EventoPago)
class EventoPagoAdmin(admin.ModelAdmin):
    list_display = ('tipo', 'proveedor', 'transaccion', 'creado')
    list_filter = ('tipo', 'proveedor')
    readonly_fields = ('transaccion', 'proveedor', 'tipo', 'datos', 'creado')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    # Es el registro de auditoría de los pagos: nadie lo borra, ni el administrador
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DireccionBitcoin)
class DireccionBitcoinAdmin(admin.ModelAdmin):
    list_display = ('direccion', 'indice', 'transaccion', 'creado')
    search_fields = ('direccion', 'transaccion__orden_compra')
    readonly_fields = ('huella', 'indice', 'direccion', 'transaccion', 'creado')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Liquidacion)
class LiquidacionAdmin(admin.ModelAdmin):
    list_display = ('comercio', 'monto', 'moneda', 'estado', 'creado', 'pagada_en')
    list_filter = ('estado', 'moneda')
    search_fields = ('comercio__email', 'codigo', 'referencia_transferencia')
    # El estado solo cambia con las acciones de abajo, que validan la transición
    readonly_fields = ('codigo', 'comercio', 'moneda', 'monto', 'datos_abono', 'transacciones', 'estado', 'creado', 'pagada_en')
    fields = readonly_fields[:7] + ('referencia_transferencia', 'pagada_en')
    actions = ['marcar_pagada', 'anular']

    def has_add_permission(self, request):
        return False

    @admin.action(description='Marcar como transferida')
    def marcar_pagada(self, request, queryset):
        from . import servicios
        n = sum(servicios.marcar_liquidacion_pagada(l.pk) for l in queryset)
        self.message_user(request, f'{n} liquidación(es) marcadas como transferidas.')

    @admin.action(description='Anular (los pagos vuelven al saldo del comercio)')
    def anular(self, request, queryset):
        n = queryset.filter(estado=Liquidacion.Estados.PENDIENTE).update(estado=Liquidacion.Estados.ANULADA)
        self.message_user(request, f'{n} liquidación(es) anuladas.')


@admin.register(CuentaMercadoPago)
class CuentaMercadoPagoAdmin(admin.ModelAdmin):
    list_display = ('comercio', 'mp_user_id', 'apodo', 'activa', 'expira', 'conectada')
    list_filter = ('activa',)
    search_fields = ('comercio__email', 'mp_user_id', 'apodo')
    # Los tokens nunca se muestran
    fields = ('comercio', 'mp_user_id', 'apodo', 'public_key', 'activa', 'error', 'expira', 'conectada', 'actualizada')
    readonly_fields = ('comercio', 'mp_user_id', 'apodo', 'public_key', 'error', 'expira', 'conectada', 'actualizada')

    def has_add_permission(self, request):
        return False

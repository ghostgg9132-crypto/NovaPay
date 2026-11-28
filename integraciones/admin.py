from django.contrib import admin
from .models import ConexionProveedor


@admin.register(ConexionProveedor)
class ConexionProveedorAdmin(admin.ModelAdmin):

    list_display = (
        'comercio',
        'proveedor',
        'estado',
        'cuenta_identificador',
        'fecha_conexion',
    )

    list_filter = (
        'proveedor',
        'estado',
    )

    search_fields = (
        'comercio__email',
        'cuenta_identificador',
    )

    readonly_fields = (
        'fecha_conexion',
        'fecha_actualizacion',
    )
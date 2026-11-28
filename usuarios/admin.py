from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.utils import timezone

from . import verificacion
from .models import RegistroPendiente, Usuario


@admin.register(RegistroPendiente)
class RegistroPendienteAdmin(admin.ModelAdmin):
    list_display = ('email', 'intentos', 'envios', 'expira', 'creado')
    readonly_fields = ('email', 'intentos', 'envios', 'ultimo_envio', 'expira', 'creado')
    exclude = ('datos', 'codigo_hash')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Usuario)
class UsuarioAdmin(UserAdmin):

    model = Usuario

    list_display = (
        'email',
        'nombre_comercio',
        'rut',
        'telefono',
        'rol',
        'aprobado',
        'is_active',
        'date_joined',
    )

    list_filter = (
        'aprobado',
        'rol',
        'is_active',
        'is_staff',
        'date_joined',
    )

    ordering = ('-date_joined',)

    search_fields = (
        'email',
        'nombre_comercio',
        'rut',
        'telefono',
    )

    list_per_page = 25

    readonly_fields = ('aprobado_en', 'last_login', 'date_joined')

    actions = [
        'aprobar_comercios',
        'suspender_comercios',
        'activar_comercios',
        'desactivar_comercios',
    ]

    @admin.action(description='Aprobar comercios (pueden cobrar)')
    def aprobar_comercios(self, request, queryset):
        cantidad = 0
        for usuario in queryset.filter(rol='comercio', aprobado=False):
            usuario.aprobado = True
            usuario.aprobado_en = timezone.now()
            usuario.save(update_fields=['aprobado', 'aprobado_en'])
            verificacion.avisar_aprobacion(usuario)
            cantidad += 1
        self.message_user(request, f'{cantidad} comercio(s) aprobados y avisados por correo.')

    @admin.action(description='Suspender comercios (dejan de poder cobrar)')
    def suspender_comercios(self, request, queryset):
        cantidad = queryset.filter(rol='comercio').update(aprobado=False)
        self.message_user(request, f'{cantidad} comercio(s) suspendidos.')

    @admin.action(description='Activar cuentas seleccionadas')
    def activar_comercios(self, request, queryset):
        cantidad = queryset.filter(
            rol='comercio'
        ).update(is_active=True)

        self.message_user(
            request,
            f'{cantidad} comercios activados correctamente.'
        )

    @admin.action(description='Desactivar cuentas seleccionadas')
    def desactivar_comercios(self, request, queryset):
        cantidad = queryset.filter(
            rol='comercio'
        ).update(is_active=False)

        self.message_user(
            request,
            f'{cantidad} comercios desactivados correctamente.'
        )

    fieldsets = (
        ('Acceso', {
            'fields': ('email', 'password')
        }),
        ('Información del comercio', {
            'fields': (
                'nombre_comercio',
                'rut',
                'telefono',
                'rol',
                'aprobado',
                'aprobado_en',
            )
        }),
        ('Permisos', {
            'fields': (
                'is_active',
                'is_staff',
                'is_superuser',
                'groups',
                'user_permissions',
            )
        }),
        ('Fechas', {
            'fields': (
                'last_login',
                'date_joined',
            )
        }),
    )

    add_fieldsets = (
        ('Crear usuario', {
            'classes': ('wide',),
            'fields': (
                'email',
                'nombre_comercio',
                'rut',
                'telefono',
                'rol',
                'password1',
                'password2',
                'is_staff',
                'is_superuser',
            ),
        }),
    )
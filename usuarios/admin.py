from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import Usuario


@admin.register(Usuario)
class UsuarioAdmin(UserAdmin):

    model = Usuario

    list_display = (
        'email',
        'nombre_comercio',
        'rut',
        'telefono',
        'rol',
        'is_active',
        'date_joined',
    )

    list_filter = (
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

    actions = [
        'activar_comercios',
        'desactivar_comercios',
    ]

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
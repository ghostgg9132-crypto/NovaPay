from django.urls import path
from . import restablecer, views

urlpatterns = [
    path('registro/', views.registro, name='registro'),

    path('registro/verificar/', views.verificar_registro, name='verificar_registro'),

    path('login/', views.iniciar_sesion, name='login'),

    path('panel/', views.panel, name='panel'),

    path(
        'preferencias-liquidacion/',
        views.preferencias_liquidacion,
        name='preferencias_liquidacion'
    ),

    path('administracion/', views.admin_panel, name='admin_panel'),

    path('logout/', views.cerrar_sesion, name='logout'),

    path('restablecer/', restablecer.PedirRestablecimiento.as_view(), name='password_reset'),
    path('restablecer/enviado/', restablecer.RestablecimientoEnviado.as_view(), name='password_reset_done'),
    path('restablecer/<uidb64>/<token>/', restablecer.NuevaContrasena.as_view(), name='password_reset_confirm'),
    path('restablecer/listo/', restablecer.RestablecimientoListo.as_view(), name='password_reset_complete'),
]
from django.urls import path
from . import views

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
]
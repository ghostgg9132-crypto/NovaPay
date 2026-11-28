from django.urls import path
from . import views

urlpatterns = [
    path(
        'mis-proveedores/',
        views.mis_proveedores,
        name='mis_proveedores'
    ),
]
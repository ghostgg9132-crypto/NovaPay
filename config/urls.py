from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from . import views

urlpatterns = [
    path('', views.inicio, name='inicio'),

    # La ruta del administrador se define en NOVAPAY_ADMIN_URL (no es /admin/ en producción)
    path(settings.NOVAPAY_ADMIN_URL, admin.site.urls),

    path('', include('usuarios.urls')),

    path('pagos/', include('pagos.urls')),

    path('integraciones/', include('integraciones.urls')),
]

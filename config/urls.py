from django.contrib import admin
from django.urls import path, include
from django.views.generic import TemplateView

urlpatterns = [
    path(
        '',
        TemplateView.as_view(template_name='index.html'),
        name='inicio'
    ),

    path('admin/', admin.site.urls),

    path('', include('usuarios.urls')),

    path('pagos/', include('pagos.urls')),

    path('integraciones/', include('integraciones.urls')),
]
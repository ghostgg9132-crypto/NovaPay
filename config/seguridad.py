"""Cabeceras de seguridad que Django no agrega por sí solo."""
from django.conf import settings


class CabecerasSeguridadMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        politica = getattr(settings, 'NOVAPAY_PERMISSIONS_POLICY', '')
        if politica:
            response.headers.setdefault('Permissions-Policy', politica)

        # Las páginas con datos de una cuenta no quedan guardadas en el navegador ni en proxies
        usuario = getattr(request, 'user', None)
        if usuario is not None and usuario.is_authenticated and 'Cache-Control' not in response.headers:
            response.headers['Cache-Control'] = 'no-store, private'

        return response

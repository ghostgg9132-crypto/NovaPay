"""Restablecimiento de contraseña (por correo o con un link generado por un administrador)."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.tokens import default_token_generator
from django.urls import reverse, reverse_lazy
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from . import verificacion


class PedirRestablecimiento(auth_views.PasswordResetView):
    template_name = 'registration/restablecer_pedir.html'
    email_template_name = 'registration/restablecer_correo.txt'
    html_email_template_name = 'correo/restablecer.html'
    subject_template_name = 'registration/restablecer_asunto.txt'
    success_url = reverse_lazy('password_reset_done')

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)
        contexto['correo_disponible'] = verificacion.correo_configurado()
        contexto['contacto'] = getattr(settings, 'NOVAPAY_CORREO_CONTACTO', '')
        return contexto

    def post(self, request, *args, **kwargs):
        if not verificacion.correo_configurado():
            return self.get(request, *args, **kwargs)
        return super().post(request, *args, **kwargs)


class RestablecimientoEnviado(auth_views.PasswordResetDoneView):
    template_name = 'registration/restablecer_enviado.html'


class NuevaContrasena(auth_views.PasswordResetConfirmView):
    template_name = 'registration/restablecer_nueva.html'
    success_url = reverse_lazy('password_reset_complete')

    def form_valid(self, form):
        respuesta = super().form_valid(form)
        # La contraseña nueva también desbloquea los intentos fallidos
        from django.core.cache import cache
        from .views import _clave_intentos
        cache.delete(_clave_intentos(form.user.email))
        verificacion.avisar_contrasena_cambiada(form.user)
        return respuesta


class RestablecimientoListo(auth_views.PasswordResetCompleteView):
    template_name = 'registration/restablecer_listo.html'


def link_restablecer(request, usuario):
    """Link de un solo uso para que el administrador se lo envíe al usuario (por ejemplo por WhatsApp)."""
    ruta = reverse('password_reset_confirm', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(usuario.pk)),
        'token': default_token_generator.make_token(usuario),
    })
    base = getattr(settings, 'NOVAPAY_URL_BASE', '') or request.build_absolute_uri('/').rstrip('/')
    return base + ruta


__all__ = ['PedirRestablecimiento', 'RestablecimientoEnviado', 'NuevaContrasena',
           'RestablecimientoListo', 'link_restablecer', 'messages']

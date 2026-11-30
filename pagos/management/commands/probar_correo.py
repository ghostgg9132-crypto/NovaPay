"""Prueba el envío de correo con la configuración actual (Brevo u otro SMTP).

Uso en el VPS:
  sudo -u novapay /opt/novapay/venv/bin/python /opt/novapay/manage.py probar_correo tu@correo.cl
  sudo -u novapay /opt/novapay/venv/bin/python /opt/novapay/manage.py probar_correo tu@correo.cl --todos

Con --todos envía una muestra de cada correo de cuentas (con datos de ejemplo, sin crear
ni modificar nada en la base de datos).
"""
import smtplib
import socket
from types import SimpleNamespace
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth.forms import PasswordResetForm
from django.core.management.base import BaseCommand, CommandError

from config import correo


def _ocultar(valor):
    if not valor:
        return '(vacío)'
    return valor[:3] + '…' + valor[-2:] if len(valor) > 8 else '***'


def _explicar(exc):
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ('El servidor rechazó el usuario o la clave (error de autenticación). '
                'En Brevo usa el "login SMTP" y una clave SMTP, no la contraseña de tu cuenta.')
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return (f'El servidor no acepta el remitente {settings.DEFAULT_FROM_EMAIL}. '
                'En Brevo, verifica el dominio o el remitente en "Remitentes y dominios".')
    if isinstance(exc, (socket.timeout, TimeoutError, ConnectionError, OSError)):
        return (f'No se pudo conectar a {settings.EMAIL_HOST}:{settings.EMAIL_PORT} ({exc.__class__.__name__}). '
                'Revisa el servidor y el puerto (Brevo: smtp-relay.brevo.com, 587).')
    return f'No se pudo enviar: {exc.__class__.__name__}: {exc}'


def _muestras(destinatario):
    """Los correos de cuentas con datos de ejemplo, enviados al destinatario de prueba."""
    from usuarios import verificacion
    from usuarios.models import Usuario

    ejemplo = Usuario(email=destinatario, nombre_comercio='Comercio de prueba',
                      rut='76.086.428-5', telefono='+56 9 1234 5678')
    pendiente = SimpleNamespace(email=destinatario, datos={'nombre_comercio': 'Comercio de prueba'})
    base = urlparse(getattr(settings, 'NOVAPAY_URL_BASE', '') or 'https://novatiendabbl.tech')

    def link_contrasena():
        PasswordResetForm().send_mail(
            'registration/restablecer_asunto.txt', 'registration/restablecer_correo.txt',
            {'email': destinatario, 'domain': base.netloc, 'site_name': 'NovaPay', 'uid': 'prueba',
             'user': ejemplo, 'token': 'link-de-prueba', 'protocol': base.scheme or 'https'},
            None, destinatario, html_email_template_name='correo/restablecer.html',
        )
        return True

    return [
        ('Código de verificación (al crear cuenta)', lambda: verificacion._enviar_codigo(pendiente, '123456')),
        ('Bienvenida: cuenta en revisión', lambda: verificacion.enviar_bienvenida(
            ejemplo, [destinatario], fail_silently=False)),
        ('Aviso a administradores: nuevo comercio', lambda: verificacion.enviar_aviso_nuevo_comercio(
            ejemplo, [destinatario], fail_silently=False)),
        ('Link para crear contraseña nueva', link_contrasena),
        ('Aviso de seguridad: contraseña cambiada', lambda: verificacion.avisar_contrasena_cambiada(
            ejemplo, [destinatario], fail_silently=False)),
        ('Comercio aprobado: «Ya puedes cobrar»', lambda: verificacion.avisar_aprobacion(
            ejemplo, [destinatario], fail_silently=False)),
    ]


class Command(BaseCommand):
    help = 'Envía correos de prueba para verificar la configuración SMTP (Brevo).'

    def add_arguments(self, parser):
        parser.add_argument('destinatario', help='Correo al que se envían las pruebas')
        parser.add_argument('--todos', action='store_true',
                            help='Envía una muestra de cada correo de cuentas (6 correos)')

    def handle(self, *args, **opciones):
        destinatario = opciones['destinatario']
        self.stdout.write('Configuración de correo:')
        if not settings.EMAIL_BACKEND.endswith('smtp.EmailBackend'):
            raise CommandError(
                'No hay servidor SMTP configurado: falta NOVAPAY_EMAIL_HOST en /opt/novapay/.env '
                '(los correos solo se muestran en el registro del servidor).'
            )
        cifrado = 'SSL' if settings.EMAIL_USE_SSL else ('STARTTLS' if settings.EMAIL_USE_TLS else 'sin cifrar')
        self.stdout.write(f'  Servidor:      {settings.EMAIL_HOST}:{settings.EMAIL_PORT} ({cifrado})')
        self.stdout.write(f'  Usuario:       {_ocultar(settings.EMAIL_HOST_USER)}')
        self.stdout.write(f'  Clave:         {"definida" if settings.EMAIL_HOST_PASSWORD else "(vacía)"}')
        self.stdout.write(f'  Remitente:     {settings.DEFAULT_FROM_EMAIL}')
        self.stdout.write(f'  Responder a:   {", ".join(correo.responder_a()) or "(no definido)"}')
        self.stdout.write(f'  Verificación con código al registrarse: '
                          f'{"activa" if getattr(settings, "NOVAPAY_VERIFICAR_CORREO", False) else "apagada"}')
        self.stdout.write('')

        if opciones['todos']:
            fallos = 0
            for nombre, enviar in _muestras(destinatario):
                try:
                    enviar()
                except Exception as exc:
                    fallos += 1
                    self.stdout.write(self.style.ERROR(f'  ✗ {nombre}: {_explicar(exc)}'))
                    if isinstance(exc, (smtplib.SMTPAuthenticationError, OSError)):
                        break   # con credenciales o conexión malas, los demás también fallarán
                else:
                    self.stdout.write(self.style.SUCCESS(f'  ✓ {nombre}'))
            if fallos:
                raise CommandError('Hubo correos que no se pudieron enviar (ver arriba).')
            self.stdout.write(self.style.SUCCESS(
                f'\nOK: se enviaron 6 correos de prueba a {destinatario}. Revisa la bandeja (y la carpeta de spam).'
            ))
            return

        try:
            enviado = correo.enviar(
                'NovaPay: correo de prueba',
                'Si estás leyendo esto, NovaPay ya puede enviar correos: códigos de verificación, '
                'bienvenidas, aprobaciones y recuperación de contraseña.',
                [destinatario],
                titulo='¡El correo de NovaPay funciona!',
                detalles=[('Servidor', f'{settings.EMAIL_HOST}:{settings.EMAIL_PORT}'),
                          ('Remitente', settings.DEFAULT_FROM_EMAIL)],
                fail_silently=False,
            )
        except Exception as exc:
            raise CommandError(_explicar(exc)) from exc

        if not enviado:
            raise CommandError('El servidor no confirmó el envío.')
        self.stdout.write(self.style.SUCCESS(
            f'OK: el servidor aceptó el correo para {destinatario}. Revisa la bandeja (y la carpeta de spam).'
        ))
        self.stdout.write('Para ver todos los correos de cuentas: agrega --todos al comando.')

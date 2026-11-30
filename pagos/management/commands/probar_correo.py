"""Prueba el envío de correo con la configuración actual (Brevo u otro SMTP).

Uso en el VPS:
  sudo -u novapay /opt/novapay/venv/bin/python /opt/novapay/manage.py probar_correo tu@correo.cl
"""
import smtplib
import socket

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from config import correo


def _ocultar(valor):
    if not valor:
        return '(vacío)'
    return valor[:3] + '…' + valor[-2:] if len(valor) > 8 else '***'


class Command(BaseCommand):
    help = 'Envía un correo de prueba para verificar la configuración SMTP (Brevo).'

    def add_arguments(self, parser):
        parser.add_argument('destinatario', help='Correo al que se envía la prueba')

    def handle(self, *args, **opciones):
        destinatario = opciones['destinatario']
        backend = settings.EMAIL_BACKEND
        self.stdout.write('Configuración de correo:')
        if not backend.endswith('smtp.EmailBackend'):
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
        self.stdout.write('')

        try:
            enviado = correo.enviar(
                'NovaPay: correo de prueba',
                'Si estás leyendo esto, NovaPay ya puede enviar correos: códigos de verificación, '
                'avisos de pagos, aprobaciones y recuperación de contraseña.',
                [destinatario],
                titulo='¡El correo de NovaPay funciona!',
                detalles=[('Servidor', f'{settings.EMAIL_HOST}:{settings.EMAIL_PORT}'),
                          ('Remitente', settings.DEFAULT_FROM_EMAIL)],
                fail_silently=False,
            )
        except smtplib.SMTPAuthenticationError as exc:
            raise CommandError(
                'El servidor rechazó el usuario o la clave (error de autenticación). '
                'En Brevo usa el "login SMTP" y una clave SMTP, no la contraseña de tu cuenta.'
            ) from exc
        except smtplib.SMTPSenderRefused as exc:
            raise CommandError(
                f'El servidor no acepta el remitente {settings.DEFAULT_FROM_EMAIL}. '
                'En Brevo, verifica el dominio o el remitente en "Remitentes y dominios".'
            ) from exc
        except (socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            raise CommandError(
                f'No se pudo conectar a {settings.EMAIL_HOST}:{settings.EMAIL_PORT} ({exc.__class__.__name__}). '
                'Revisa el servidor y el puerto (Brevo: smtp-relay.brevo.com, 587).'
            ) from exc
        except Exception as exc:
            raise CommandError(f'No se pudo enviar: {exc.__class__.__name__}: {exc}') from exc

        if not enviado:
            raise CommandError('El servidor no confirmó el envío.')
        self.stdout.write(self.style.SUCCESS(
            f'OK: el servidor aceptó el correo para {destinatario}. Revisa la bandeja (y la carpeta de spam).'
        ))

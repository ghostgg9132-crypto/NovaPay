"""Envío de correos de NovaPay (Brevo u otro servidor SMTP).

Cada correo sale en dos versiones: texto plano (lo que leen los filtros y algunos
clientes) y HTML con la marca de NovaPay. Las respuestas van a NOVAPAY_EMAIL_RESPONDER_A.
"""
import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

logger = logging.getLogger('novapay.correo')


def responder_a():
    direccion = getattr(settings, 'NOVAPAY_EMAIL_RESPONDER_A', '') or getattr(settings, 'NOVAPAY_CORREO_CONTACTO', '')
    return [direccion] if direccion else []


def enviar(asunto, texto, destinatarios, *, titulo='', boton_texto='', boton_url='', detalles=None,
           fail_silently=True):
    """Envía un correo con versión texto y HTML. Devuelve True si el servidor lo aceptó.

    - texto: párrafos separados por una línea en blanco (también es la versión de texto plano).
    - detalles: lista de pares (etiqueta, valor) que se muestran como tabla en el HTML.
    """
    destinatarios = [d for d in dict.fromkeys(destinatarios) if d]
    if not destinatarios:
        return False

    cuerpo = texto
    if detalles:
        cuerpo += '\n\n' + '\n'.join(f'{etiqueta}: {valor}' for etiqueta, valor in detalles)
    if boton_url:
        cuerpo += f'\n\n{boton_texto or "Abrir"}: {boton_url}'
    cuerpo += '\n\nEquipo NovaPay'

    html = render_to_string('correo/base.html', {
        'asunto': asunto,
        'titulo': titulo or asunto,
        'parrafos': [p.strip() for p in texto.split('\n\n') if p.strip()],
        'detalles': detalles or [],
        'boton_texto': boton_texto,
        'boton_url': boton_url,
        'url_base': getattr(settings, 'NOVAPAY_URL_BASE', ''),
    })
    mensaje = EmailMultiAlternatives(
        subject=asunto, body=cuerpo, from_email=None, to=destinatarios, reply_to=responder_a(),
    )
    mensaje.attach_alternative(html, 'text/html')
    try:
        return bool(mensaje.send(fail_silently=False))
    except Exception:
        logger.exception('No se pudo enviar el correo "%s" a %s', asunto, ', '.join(destinatarios))
        if not fail_silently:
            raise
        return False

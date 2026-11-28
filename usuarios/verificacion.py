"""Verificación del correo con un código de 6 dígitos antes de crear la cuenta."""
import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import RegistroPendiente, Usuario

logger = logging.getLogger('novapay.usuarios')

MINUTOS_VIGENCIA = 15
MAX_INTENTOS = 5
MAX_ENVIOS = 5
SEGUNDOS_ENTRE_ENVIOS = 60


class ErrorVerificacion(Exception):
    """Mensaje que se puede mostrar al usuario."""


def correo_configurado():
    """En producción no se puede registrar nadie si no hay servidor de correo."""
    sin_envio_real = settings.EMAIL_BACKEND in (
        'django.core.mail.backends.console.EmailBackend',
        'django.core.mail.backends.dummy.EmailBackend',
    )
    return settings.DEBUG or not sin_envio_real


def _hash(pendiente_id, codigo):
    mensaje = f'{pendiente_id}:{codigo}'.encode()
    return hmac.new(settings.SECRET_KEY.encode(), mensaje, hashlib.sha256).hexdigest()


def _nuevo_codigo():
    return f'{secrets.randbelow(1_000_000):06d}'


def _enviar_codigo(pendiente, codigo):
    try:
        send_mail(
            subject=f'Tu código de verificación de NovaPay: {codigo}',
            message=(
                f'Hola,\n\n'
                f'Tu código para crear la cuenta de "{pendiente.datos.get("nombre_comercio", "tu comercio")}" '
                f'en NovaPay es:\n\n    {codigo}\n\n'
                f'Vence en {MINUTOS_VIGENCIA} minutos. Si no fuiste tú, ignora este correo.\n'
            ),
            from_email=None,
            recipient_list=[pendiente.email],
            fail_silently=False,
        )
    except Exception as exc:
        logger.exception('No se pudo enviar el código a %s', pendiente.email)
        raise ErrorVerificacion(
            'No pudimos enviar el correo con tu código. Intenta nuevamente en unos minutos.'
        ) from exc


def iniciar_registro(form):
    """Guarda los datos del formulario ya validado y envía el código. No crea la cuenta."""
    datos = form.cleaned_data
    email = datos['email']
    ahora = timezone.now()

    # Un registro pendiente anterior del mismo correo queda reemplazado
    RegistroPendiente.objects.filter(email=email).delete()

    pendiente = RegistroPendiente.objects.create(
        email=email,
        datos={
            'nombre_comercio': datos.get('nombre_comercio', ''),
            'rut': datos.get('rut', ''),
            'telefono': datos.get('telefono', ''),
            'password': make_password(datos['password1']),
        },
        codigo_hash='-',
        ultimo_envio=ahora,
        expira=ahora + timedelta(minutes=MINUTOS_VIGENCIA),
    )
    codigo = _nuevo_codigo()
    pendiente.codigo_hash = _hash(pendiente.pk, codigo)
    pendiente.save(update_fields=['codigo_hash'])

    try:
        _enviar_codigo(pendiente, codigo)
    except ErrorVerificacion:
        pendiente.delete()
        raise
    return pendiente


def reenviar_codigo(pendiente):
    ahora = timezone.now()
    espera = SEGUNDOS_ENTRE_ENVIOS - (ahora - pendiente.ultimo_envio).total_seconds()
    if espera > 0:
        raise ErrorVerificacion(f'Espera {int(espera) + 1} segundos antes de pedir otro código.')
    if pendiente.envios >= MAX_ENVIOS:
        raise ErrorVerificacion('Pediste demasiados códigos. Vuelve a registrarte más tarde.')

    codigo = _nuevo_codigo()
    pendiente.codigo_hash = _hash(pendiente.pk, codigo)
    pendiente.intentos = 0
    pendiente.envios += 1
    pendiente.ultimo_envio = ahora
    pendiente.expira = ahora + timedelta(minutes=MINUTOS_VIGENCIA)
    pendiente.save()
    _enviar_codigo(pendiente, codigo)


def validar_codigo(pendiente_id, codigo):
    """Si el código es correcto crea la cuenta del comercio y la devuelve."""
    codigo = (codigo or '').strip().replace(' ', '')
    error = None

    with transaction.atomic():
        pendiente = RegistroPendiente.objects.select_for_update().filter(pk=pendiente_id).first()
        if pendiente is None:
            raise ErrorVerificacion('El registro expiró. Vuelve a completar el formulario.')

        if pendiente.expira <= timezone.now():
            raise ErrorVerificacion('El código venció. Pide uno nuevo.')

        if pendiente.intentos >= MAX_INTENTOS:
            raise ErrorVerificacion('Superaste los intentos permitidos. Pide un código nuevo.')

        if not (len(codigo) == 6 and codigo.isdigit()) or not hmac.compare_digest(
            pendiente.codigo_hash, _hash(pendiente.pk, codigo)
        ):
            # El intento fallido se guarda ANTES de avisar el error (si no, el rollback lo borraría)
            pendiente.intentos += 1
            pendiente.save(update_fields=['intentos'])
            restantes = MAX_INTENTOS - pendiente.intentos
            error = (
                f'Código incorrecto. Te quedan {restantes} intento{"s" if restantes != 1 else ""}.'
                if restantes else 'Código incorrecto. Pide un código nuevo.'
            )

    if error:
        raise ErrorVerificacion(error)

    with transaction.atomic():
        pendiente = RegistroPendiente.objects.select_for_update().filter(pk=pendiente_id).first()
        if pendiente is None:
            raise ErrorVerificacion('El registro expiró. Vuelve a completar el formulario.')

        datos = pendiente.datos
        # Alguien pudo registrar el mismo correo o RUT mientras tanto
        if Usuario.objects.filter(email=pendiente.email).exists():
            pendiente.delete()
            raise ErrorVerificacion('Ya existe una cuenta con este correo. Inicia sesión.')
        if datos.get('rut') and Usuario.objects.filter(rut=datos['rut']).exists():
            pendiente.delete()
            raise ErrorVerificacion('Ya existe un comercio con este RUT.')

        try:
            usuario = Usuario(
                email=pendiente.email,
                nombre_comercio=datos.get('nombre_comercio', ''),
                rut=datos.get('rut', ''),
                telefono=datos.get('telefono', ''),
                rol=Usuario.Roles.COMERCIO,
                aprobado=False,
            )
            usuario.password = datos['password']
            usuario.save()
        except IntegrityError as exc:
            raise ErrorVerificacion('Ya existe una cuenta con estos datos.') from exc

        pendiente.delete()

    transaction.on_commit(lambda: avisar_administradores(usuario.pk))
    return usuario


def limpiar_vencidos():
    return RegistroPendiente.objects.filter(
        expira__lt=timezone.now() - timedelta(days=1)
    ).delete()[0]


def avisar_administradores(usuario_id):
    try:
        usuario = Usuario.objects.get(pk=usuario_id)
        destinatarios = list(
            Usuario.objects.filter(is_superuser=True, is_active=True).values_list('email', flat=True)
        )
        if not destinatarios:
            return
        base = getattr(settings, 'NOVAPAY_URL_BASE', '')
        send_mail(
            subject=f'NovaPay: nuevo comercio por aprobar ({usuario.nombre_comercio or usuario.email})',
            message=(
                f'Se registró un comercio nuevo y espera aprobación:\n\n'
                f'Comercio: {usuario.nombre_comercio}\nRUT: {usuario.rut}\n'
                f'Correo: {usuario.email}\nTeléfono: {usuario.telefono}\n\n'
                f'Revísalo y apruébalo en {base}/admin/usuarios/usuario/?aprobado__exact=0'
            ),
            from_email=None,
            recipient_list=destinatarios,
            fail_silently=True,
        )
    except Exception:
        logger.exception('No se pudo avisar a los administradores')


def avisar_aprobacion(usuario):
    base = getattr(settings, 'NOVAPAY_URL_BASE', '')
    send_mail(
        subject='NovaPay: tu comercio fue aprobado',
        message=(
            f'Hola {usuario.nombre_comercio or usuario.email},\n\n'
            'Tu comercio fue aprobado. Ya puedes crear cobros y recibir pagos en NovaPay.\n\n'
            f'Ingresa en {base}/login/'
        ),
        from_email=None,
        recipient_list=[usuario.email],
        fail_silently=True,
    )

import re
import json
import logging
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST
from django.utils import timezone
from datetime import timedelta

from . import mp_marketplace, proveedores, servicios
from .forms import EnlacePagoForm
from .models import CuentaMercadoPago, EnlacePago, Liquidacion, Transaccion
from .proveedores import ErrorProveedor, ResultadoPago
from .proveedores.mercadopago import firma_valida

logger = logging.getLogger('novapay.pagos')

CLAVE_CACHE_DOLAR = 'novapay:dolar'


# ---------------------------------------------------------------------------
# Tipo de cambio
# ---------------------------------------------------------------------------

def obtener_dolar():
    """Devuelve (valor, fecha) del dólar, reutilizando el último valor por un rato."""
    en_cache = cache.get(CLAVE_CACHE_DOLAR)
    if en_cache:
        return Decimal(en_cache[0]), en_cache[1]

    valor, fecha = consultar_dolar_api()
    cache.set(
        CLAVE_CACHE_DOLAR,
        (str(valor), fecha),
        getattr(settings, 'NOVAPAY_DOLAR_CACHE_SEGUNDOS', 3600)
    )
    return valor, fecha


def consultar_dolar_api():
    url = 'https://mindicador.cl/api/dolar'

    solicitud = urllib.request.Request(
        url,
        headers={'User-Agent': 'NovaPay/1.0'}
    )

    with urllib.request.urlopen(solicitud, timeout=10) as respuesta:
        datos = json.loads(respuesta.read().decode('utf-8'))

    serie = datos.get('serie', [])

    if not serie:
        raise ValueError('No hay datos del dólar disponibles.')

    return Decimal(str(serie[0]['valor'])), serie[0]['fecha']


def es_comercio(usuario):
    return usuario.is_authenticated and usuario.rol == 'comercio'


@login_required
def conversion_moneda(request):
    if not es_comercio(request.user):
        return redirect('panel')

    resultado = None
    error = None
    tasa = None
    fecha_tasa = None

    try:
        tasa, fecha_tasa = obtener_dolar()
    except Exception:
        error = 'No fue posible consultar el tipo de cambio. Intenta nuevamente.'

    if request.method == 'POST':
        try:
            monto = Decimal(request.POST.get('monto', '0'))
            moneda = request.POST.get('moneda', 'USD')

            if not monto.is_finite() or monto <= 0:
                raise ValueError('El monto debe ser mayor que cero.')

            if monto > Decimal('999999999999'):
                raise ValueError('El monto es demasiado grande.')

            if moneda not in ('USD', 'CLP'):
                raise ValueError('Selecciona una moneda válida.')

            if tasa is None:
                raise ValueError('No hay tipo de cambio disponible.')

            if moneda == 'USD':
                convertido = (monto * tasa).quantize(Decimal('1'))
                moneda_resultado = 'CLP'
            else:
                convertido = (monto / tasa).quantize(Decimal('0.01'))
                moneda_resultado = 'USD'

            resultado = {
                'monto': monto,
                'moneda_origen': moneda,
                'convertido': convertido,
                'moneda_resultado': moneda_resultado,
            }

            error = None

        except (InvalidOperation, ValueError) as exc:
            error = str(exc) if isinstance(exc, ValueError) else 'Ingresa un monto válido.'

        except Exception:
            error = 'No se pudo realizar la conversión.'

    contexto = {
        'resultado': resultado,
        'error': error,
        'tasa_dolar': tasa,
        'fecha_tasa': fecha_tasa,
    }

    return render(request, 'pagos/conversion.html', contexto)


# ---------------------------------------------------------------------------
# Comercio: cobros, transacciones y liquidaciones
# ---------------------------------------------------------------------------

@login_required
def crear_enlace(request):
    if not es_comercio(request.user):
        messages.error(request, 'Solo los comercios pueden crear cobros.')
        return redirect('panel')

    if not request.user.aprobado:
        messages.warning(
            request,
            'Tu comercio está en revisión. Podrás crear cobros cuando un administrador lo apruebe.'
        )
        return redirect('panel')

    if request.method == 'POST':
        form = EnlacePagoForm(request.POST)

        if form.is_valid():
            enlace = form.save(commit=False)
            enlace.comercio = request.user
            enlace.save()

            messages.success(
                request,
                'Link de pago creado. Compártelo con tu cliente para que pague.'
            )
            return redirect('detalle_enlace', codigo=enlace.codigo)
    else:
        form = EnlacePagoForm()

    return render(
        request,
        'pagos/crear_enlace.html',
        {'form': form}
    )


@login_required
def mis_enlaces(request):
    if not es_comercio(request.user):
        return redirect('panel')

    servicios.expirar_enlaces()

    enlaces = EnlacePago.objects.filter(
        comercio=request.user
    ).order_by('-creado')

    return render(
        request,
        'pagos/mis_enlaces.html',
        {'enlaces': enlaces}
    )


@login_required
def detalle_enlace(request, codigo):
    """Vista del comercio de un link de pago: URL, QR, compartir y pagos recibidos."""
    enlace = get_object_or_404(EnlacePago, codigo=codigo, comercio=request.user)
    enlace.actualizar_expiracion()

    url = _url_absoluta(request, reverse('detalle_pago', args=[enlace.codigo]))

    import segno
    qr = segno.make(url, error='m').svg_inline(scale=4, dark='#101827', light='#ffffff')

    texto = f'Hola, aquí puedes pagar "{enlace.descripcion}" de forma segura: {url}'
    return render(request, 'pagos/detalle_enlace.html', {
        'enlace': enlace,
        'url': url,
        'qr': qr,
        'whatsapp': 'https://wa.me/?text=' + urllib.parse.quote(texto),
        'correo': 'mailto:?subject=' + urllib.parse.quote(f'Link de pago: {enlace.descripcion}')
                  + '&body=' + urllib.parse.quote(texto),
        'transacciones': enlace.transacciones.order_by('-creado'),
    })


@login_required
def mis_transacciones(request):
    if not es_comercio(request.user):
        return redirect('panel')

    transacciones = Transaccion.objects.filter(
        enlace__comercio=request.user
    ).select_related('enlace').order_by('-creado')

    estado = request.GET.get('estado', '')
    if estado in Transaccion.Estados.values:
        transacciones = transacciones.filter(estado=estado)

    return render(
        request,
        'pagos/mis_transacciones.html',
        {
            'transacciones': transacciones,
            'estados': Transaccion.Estados.choices,
            'estado_actual': estado,
        }
    )


@login_required
def detalle_transaccion(request, codigo):
    transaccion = get_object_or_404(
        Transaccion.objects.select_related('enlace'),
        codigo=codigo,
        enlace__comercio=request.user,
    )
    liquidacion = transaccion.liquidaciones.exclude(estado=Liquidacion.Estados.ANULADA).order_by('-creado').first()
    return render(request, 'pagos/detalle_transaccion.html', {
        'transaccion': transaccion,
        'eventos': transaccion.eventos.all()[:20],
        'liquidacion': liquidacion,
        'datos_abono': request.user.datos_abono(transaccion.moneda),
    })


@login_required
@require_POST
def reembolsar_transaccion(request, codigo):
    transaccion = get_object_or_404(
        Transaccion,
        codigo=codigo,
        enlace__comercio=request.user,
    )
    try:
        servicios.reembolsar(transaccion.pk, usuario=request.user)
        messages.success(request, 'El pago fue reembolsado al cliente.')
    except servicios.ErrorPago as exc:
        messages.error(request, str(exc))

    return redirect('detalle_transaccion', codigo=transaccion.codigo)


@login_required
@require_POST
def cancelar_enlace(request, codigo):
    enlace = get_object_or_404(
        EnlacePago,
        codigo=codigo,
        comercio=request.user
    )

    if not enlace.puede_cancelarse:
        messages.error(
            request,
            'Solo se pueden cancelar cobros pendientes.'
        )
    else:
        actualizados = EnlacePago.objects.filter(
            pk=enlace.pk, estado=EnlacePago.Estados.PENDIENTE
        ).update(estado=EnlacePago.Estados.CANCELADO)
        if actualizados:
            messages.success(request, 'El cobro fue cancelado.')
        else:
            messages.error(request, 'El cobro cambió de estado y no se pudo cancelar.')

    return redirect('mis_enlaces')


@login_required
def mis_liquidaciones(request):
    if not es_comercio(request.user):
        return redirect('panel')

    pendientes = servicios.saldo_por_liquidar(request.user)
    saldo = {}
    for t in pendientes:
        saldo[t.moneda] = saldo.get(t.moneda, Decimal('0')) + t.monto_comercio

    return render(request, 'pagos/mis_liquidaciones.html', {
        'liquidaciones': Liquidacion.objects.filter(comercio=request.user),
        'saldo': sorted(saldo.items()),
        'datos_abono': request.user.datos_abono(),
    })


# ---------------------------------------------------------------------------
# Página pública de pago
# ---------------------------------------------------------------------------

def _url_absoluta(request, ruta):
    base = getattr(settings, 'NOVAPAY_URL_BASE', '').rstrip('/')
    if base:
        return base + ruta
    return request.build_absolute_uri(ruta)


def detalle_pago(request, codigo):
    enlace = get_object_or_404(
        EnlacePago.objects.select_related('comercio'),
        codigo=codigo
    )
    enlace.actualizar_expiracion()

    monto_clp = None
    if enlace.disponible_para_pago and enlace.moneda == EnlacePago.Monedas.USD:
        try:
            monto_clp, _ = servicios.monto_en_clp(enlace)
        except servicios.ErrorPago:
            monto_clp = None

    pago_aprobado = enlace.transacciones.filter(
        estado=Transaccion.Estados.APROBADA
    ).order_by('-autorizado').first()
    comercio_habilitado = enlace.comercio.puede_cobrar
    medios_disponibles = proveedores.disponibles() if comercio_habilitado else []

    return render(
        request,
        'pagos/detalle_pago.html',
        {
            'enlace': enlace,
            'comercio_habilitado': comercio_habilitado,
            'proveedores': medios_disponibles,
            'usa_mercadopago': any(p.clave == 'mercadopago' for p in medios_disponibles),
            'monto_clp': monto_clp,
            'pago_aprobado': pago_aprobado,
        }
    )


@require_POST
def iniciar_pago(request, codigo):
    enlace = get_object_or_404(EnlacePago, codigo=codigo)

    if _limite_superado(request, 'iniciar_pago', 15, 600):
        messages.error(request, 'Demasiados intentos de pago seguidos. Espera unos minutos e intenta de nuevo.')
        return redirect('detalle_pago', codigo=codigo)
    clave = request.POST.get('proveedor', '')
    email = request.POST.get('email', '').strip()
    nombre = ' '.join(request.POST.get('nombre', '').split())[:120]
    device_id = request.POST.get('device_id', '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_\-:.]{1,200}', device_id):
        device_id = ''

    if email:
        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, 'Ingresa un correo electrónico válido.')
            return redirect('detalle_pago', codigo=codigo)
    elif clave == 'flow':
        messages.error(request, 'Flow necesita tu correo electrónico para enviarte el comprobante.')
        return redirect('detalle_pago', codigo=codigo)

    if clave == 'webpay':
        url_retorno = _url_absoluta(request, reverse('retorno_webpay'))
    elif clave == 'binance':
        url_retorno = _url_absoluta(request, '/pagos/retorno/binance/__CODIGO__/')
    elif clave == 'flow':
        url_retorno = _url_absoluta(request, '/pagos/retorno/flow/__CODIGO__/')
    elif clave == 'mercadopago':
        url_retorno = _url_absoluta(request, '/pagos/retorno/mercadopago/__CODIGO__/')
    else:
        url_retorno = ''

    url_notificacion = {
        'flow': _url_absoluta(request, reverse('webhook_flow')),
        'mercadopago': _url_absoluta(request, reverse('webhook_mercadopago')),
        'binance': _url_absoluta(request, reverse('webhook_binance')),
    }.get(clave, '')

    try:
        transaccion, inicio = servicios.iniciar_pago(
            enlace.pk, clave, email, url_retorno, url_notificacion,
            nombre_pagador=nombre, device_id=device_id,
        )
    except servicios.ErrorPago as exc:
        messages.error(request, str(exc))
        return redirect('detalle_pago', codigo=codigo)

    if inicio.metodo_http == 'POST':
        return render(request, 'pagos/redirigir.html', {'inicio': inicio, 'transaccion': transaccion})

    return redirect(inicio.url)


def comprobante(request, codigo):
    transaccion = get_object_or_404(
        Transaccion.objects.select_related('enlace__comercio'),
        codigo=codigo
    )
    return render(request, 'pagos/comprobante.html', {'transaccion': transaccion})


# ---------------------------------------------------------------------------
# Retorno desde los proveedores (el navegador del pagador vuelve aquí)
# ---------------------------------------------------------------------------

def _procesar(request, transaccion, consulta, origen):
    """Consulta al proveedor y aplica el resultado; nunca confía en el navegador."""
    try:
        resultado = consulta()
    except ErrorProveedor:
        messages.warning(
            request,
            'No pudimos confirmar tu pago con el proveedor todavía. '
            'Si se aprobó, se verá reflejado en unos minutos.'
        )
        return transaccion
    return servicios.aplicar_resultado(transaccion.pk, resultado, origen)


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def retorno_webpay(request):
    datos = request.POST if request.method == 'POST' else request.GET
    token_ws = datos.get('token_ws')
    tbk_token = datos.get('TBK_TOKEN')
    orden = datos.get('TBK_ORDEN_COMPRA')
    webpay = proveedores.obtener_cualquiera('webpay')

    reintentables = (
        Transaccion.Estados.PENDIENTE, Transaccion.Estados.ANULADA, Transaccion.Estados.RECHAZADA,
    )

    if token_ws and not tbk_token:
        # Flujo normal: siempre se intenta el commit mientras no esté aprobada
        transaccion = get_object_or_404(Transaccion, token_proveedor=token_ws, proveedor='webpay')
        if transaccion.estado in reintentables:
            transaccion = _procesar(request, transaccion, lambda: webpay.confirmar(token_ws), 'retorno')
    elif tbk_token or orden:
        # El pagador anuló, hubo error en el formulario o se acabó el tiempo
        sesion = datos.get('TBK_ID_SESION', '')
        token = tbk_token or token_ws
        if token:
            transaccion = get_object_or_404(Transaccion, token_proveedor=token, proveedor='webpay')
        else:
            transaccion = get_object_or_404(Transaccion, orden_compra=orden, proveedor='webpay')

        if not sesion or str(transaccion.codigo)[:61] != sesion:
            return HttpResponseBadRequest('Sesión inválida.')

        # Sin token (tiempo agotado) no se anula un pago recién iniciado: lo resuelve la conciliación
        reciente = transaccion.creado > timezone.now() - timedelta(minutes=6)

        def consulta():
            try:
                resultado = webpay.consultar(transaccion)
            except ErrorProveedor as exc:
                # Webpay no permite consultar algunos pagos abortados: no hubo cobro
                if exc.status is None:
                    raise
                resultado = ResultadoPago(estado='pendiente', datos=exc.datos)
            if resultado.estado == 'pendiente' and (token or not reciente):
                resultado.estado = 'anulada'
                resultado.detalle = 'El pagador anuló el pago o se agotó el tiempo.'
            return resultado

        if transaccion.estado == Transaccion.Estados.PENDIENTE:
            transaccion = _procesar(request, transaccion, consulta, 'retorno')
    else:
        return HttpResponseBadRequest('Faltan datos de Webpay.')

    return redirect('comprobante', codigo=transaccion.codigo)


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def retorno_flow(request, codigo):
    transaccion = get_object_or_404(Transaccion, codigo=codigo, proveedor='flow')
    token = request.POST.get('token') or request.GET.get('token') or transaccion.token_proveedor
    flow = proveedores.obtener_cualquiera('flow')

    if token != transaccion.token_proveedor:
        return HttpResponseBadRequest('Token inválido.')

    if not transaccion.es_final:
        transaccion = _procesar(request, transaccion, lambda: flow.consultar_token(token), 'retorno')

    return redirect('comprobante', codigo=transaccion.codigo)


@require_http_methods(['GET'])
def retorno_mercadopago(request, codigo):
    transaccion = get_object_or_404(Transaccion, codigo=codigo, proveedor='mercadopago')
    mp = proveedores.obtener_cualquiera('mercadopago')
    payment_id = request.GET.get('payment_id') or request.GET.get('collection_id')

    if not transaccion.es_final:
        def consulta():
            if payment_id and payment_id.isdigit():
                resultado = mp.consultar_pago(payment_id, token=mp._token_para(transaccion))
                # Un payment_id de otra compra se ignora y se busca por la orden propia
                if resultado.orden_compra == transaccion.orden_compra:
                    return resultado
            return mp.consultar(transaccion)
        transaccion = _procesar(request, transaccion, consulta, 'retorno')

    return redirect('comprobante', codigo=transaccion.codigo)


# ---------------------------------------------------------------------------
# Webhooks (el proveedor avisa directamente al servidor)
# ---------------------------------------------------------------------------

@csrf_exempt
@require_POST
def webhook_flow(request):
    token = request.POST.get('token', '')
    servicios.registrar_evento('webhook', proveedor='flow', datos={'token': token})

    transaccion = Transaccion.objects.filter(token_proveedor=token, proveedor='flow').first()
    if not token or transaccion is None:
        return HttpResponse(status=200)  # Flow reintenta si no respondemos 200

    flow = proveedores.obtener_cualquiera('flow')
    try:
        resultado = flow.consultar_token(token)
    except ErrorProveedor:
        return HttpResponse(status=503)  # que Flow vuelva a intentar

    servicios.aplicar_resultado(transaccion.pk, resultado, 'webhook')
    return HttpResponse(status=200)


@csrf_exempt
@require_POST
def webhook_flow_reembolso(request):
    servicios.registrar_evento('webhook_reembolso', proveedor='flow', datos={'token': request.POST.get('token', '')})
    return HttpResponse(status=200)


@csrf_exempt
@require_POST
def webhook_mercadopago(request):
    try:
        cuerpo = json.loads(request.body or b'{}')
    except ValueError:
        cuerpo = {}

    tipo = cuerpo.get('type') or request.GET.get('type') or request.GET.get('topic')
    data_id = (
        (cuerpo.get('data') or {}).get('id')
        or request.GET.get('data.id')
        or request.GET.get('id')
    )

    secreto = getattr(settings, 'MERCADOPAGO_WEBHOOK_SECRET', '')
    if secreto and not firma_valida(
        request.headers.get('x-signature'),
        request.headers.get('x-request-id'),
        request.GET.get('data.id') or data_id,
        secreto,
    ):
        logger.warning('Webhook de Mercado Pago con firma inválida')
        return HttpResponse(status=401)

    servicios.registrar_evento('webhook', proveedor='mercadopago', datos={'tipo': tipo, 'id': data_id})

    if tipo != 'payment' or not data_id or not str(data_id).isdigit():
        return HttpResponse(status=200)

    mp = proveedores.obtener_cualquiera('mercadopago')
    # Pagos con Split: el aviso trae el id de la cuenta del comercio que recibió el dinero
    token = None
    vendedor = str(cuerpo.get('user_id') or request.GET.get('user_id') or '')
    if vendedor.isdigit() and CuentaMercadoPago.objects.filter(mp_user_id=vendedor).exists():
        try:
            token = mp_marketplace.token_de(vendedor)
        except ErrorProveedor:
            return HttpResponse(status=503)
    try:
        resultado = mp.consultar_pago(data_id, token=token)
    except ErrorProveedor:
        return HttpResponse(status=503)

    transaccion = Transaccion.objects.filter(
        orden_compra=resultado.orden_compra, proveedor='mercadopago'
    ).first()
    # El pago debe venir de la misma cuenta con la que se creó el cobro
    if transaccion is not None and transaccion.mp_vendedor_id == (vendedor if token else ''):
        servicios.aplicar_resultado(transaccion.pk, resultado, 'webhook')

    return HttpResponse(status=200)


# ---------------------------------------------------------------------------
# Binance Pay
# ---------------------------------------------------------------------------

@require_http_methods(['GET'])
def retorno_binance(request, codigo):
    transaccion = get_object_or_404(Transaccion, codigo=codigo, proveedor='binance')
    if not transaccion.es_final:
        binance = proveedores.obtener_cualquiera('binance')
        transaccion = _procesar(request, transaccion, lambda: binance.consultar(transaccion), 'retorno')
    return redirect('comprobante', codigo=transaccion.codigo)


@csrf_exempt
@require_POST
def webhook_binance(request):
    """Binance avisa un cambio; igual se consulta la orden directamente a Binance."""
    respuesta_ok = JsonResponse({'returnCode': 'SUCCESS', 'returnMessage': None})
    try:
        cuerpo = json.loads(request.body or b'{}')
        datos = cuerpo.get('data') or {}
        if isinstance(datos, str):
            datos = json.loads(datos)
    except ValueError:
        return respuesta_ok

    orden = str(datos.get('merchantTradeNo') or '')
    servicios.registrar_evento('webhook', proveedor='binance', datos={
        'bizType': cuerpo.get('bizType'), 'bizStatus': cuerpo.get('bizStatus'), 'orden': orden,
    })

    transaccion = Transaccion.objects.filter(orden_compra=orden, proveedor='binance').first()
    if transaccion is None:
        return respuesta_ok

    binance = proveedores.obtener_cualquiera('binance')
    try:
        resultado = binance.consultar(transaccion)
    except ErrorProveedor:
        return JsonResponse({'returnCode': 'FAIL', 'returnMessage': 'reintentar'}, status=503)

    servicios.aplicar_resultado(transaccion.pk, resultado, 'webhook')
    return respuesta_ok


# ---------------------------------------------------------------------------
# Cripto a billetera propia (USDT TRON, USDT/USDC en Polygon y BSC, Bitcoin)
# ---------------------------------------------------------------------------

def _revisar_usdt(transaccion):
    """Consulta la blockchain como máximo cada 15 segundos por cobro (la billetera se lee una vez cada 10 s)."""
    usdt = proveedores.obtener_cualquiera(transaccion.proveedor)
    if (
        transaccion.estado not in (Transaccion.Estados.PENDIENTE, Transaccion.Estados.ANULADA)
        or transaccion.requiere_revision
        or not usdt.en_ventana(transaccion)
    ):
        return transaccion
    if not cache.add(f'novapay:usdt:{transaccion.pk}', 1, 15):
        return transaccion

    try:
        resultado = usdt.consultar(transaccion)
    except ErrorProveedor:
        return transaccion
    if resultado.estado == 'pendiente':
        # Para mostrar al pagador, por ejemplo, "Recibimos tu pago: esperando confirmación"
        cache.set(f'novapay:cripto:detalle:{transaccion.pk}', resultado.detalle, 120)
        return transaccion
    if transaccion.estado == Transaccion.Estados.ANULADA and resultado.estado != 'aprobada':
        return transaccion
    return servicios.aplicar_resultado(transaccion.pk, resultado, 'blockchain')


def _ip(request):
    # Detrás de nginx la IP real viene en X-Real-IP (gunicorn solo escucha en localhost)
    return request.META.get('HTTP_X_REAL_IP') or request.META.get('REMOTE_ADDR', '')


def _limite_superado(request, grupo, maximo, segundos):
    clave = f'novapay:limite:{grupo}:{_ip(request)}'
    if cache.add(clave, 1, segundos):
        return False
    try:
        return cache.incr(clave) > maximo
    except ValueError:
        return False


@require_http_methods(['GET', 'POST'])
def pago_usdt(request, codigo):
    transaccion = get_object_or_404(
        Transaccion.objects.select_related('enlace__comercio'), codigo=codigo,
        proveedor__in=proveedores.claves_billetera_propia(),
    )
    usdt = proveedores.obtener_cualquiera(transaccion.proveedor)

    if request.method == 'POST' and _limite_superado(request, 'usdt_verificar', 20, 300):
        messages.warning(request, 'Demasiadas verificaciones seguidas. Espera un momento; la página se actualiza sola.')
        return redirect('pago_usdt', codigo=transaccion.codigo)

    transaccion = _revisar_usdt(transaccion)
    if transaccion.estado == Transaccion.Estados.APROBADA:
        return redirect('comprobante', codigo=transaccion.codigo)

    if request.method == 'POST':
        messages.info(request, 'Todavía no vemos tu transferencia confirmada. Puede tardar 1 a 3 minutos.')
        return redirect('pago_usdt', codigo=transaccion.codigo)

    vence = usdt.vence(transaccion)
    vencido = transaccion.estado == Transaccion.Estados.ANULADA or timezone.now() > vence
    monto = format(transaccion.monto_cobrado.normalize(), 'f')

    import segno
    qr = segno.make(usdt.contenido_qr(transaccion), error='m').svg_inline(scale=5, dark='#101827', light='#ffffff')

    return render(request, 'pagos/pago_usdt.html', {
        'transaccion': transaccion,
        'direccion': usdt.direccion_de(transaccion),
        'monto': monto,
        'moneda': usdt.moneda_cobro,
        'vence': vence,
        'vencido': vencido,
        'red_prueba': usdt.es_prueba,
        'red': usdt.red,
        'red_nombre': usdt.red_nombre,
        'aviso_red': usdt.aviso_red,
        'tiempo_confirmacion': usdt.tiempo_confirmacion,
        'es_bitcoin': usdt.moneda_cobro == 'BTC',
        'estado_red': cache.get(f'novapay:cripto:detalle:{transaccion.pk}', ''),
        'qr': qr,
    })


# ---------------------------------------------------------------------------
# Simulador (solo desarrollo)
# ---------------------------------------------------------------------------

def simulador_pago(request, codigo):
    if not proveedores.obtener('simulador'):
        raise Http404

    transaccion = get_object_or_404(Transaccion, codigo=codigo, proveedor='simulador')

    if request.method == 'POST' and not transaccion.es_final:
        decision = request.POST.get('decision')
        estado = {'aprobar': 'aprobada', 'rechazar': 'rechazada', 'anular': 'anulada'}.get(decision)
        if estado:
            servicios.aplicar_resultado(transaccion.pk, ResultadoPago(
                estado=estado,
                monto=transaccion.monto_cobrado,
                orden_compra=transaccion.orden_compra,
                referencia=f'SIM-{transaccion.orden_compra}',
                codigo_autorizacion='123456' if estado == 'aprobada' else '',
                ultimos_digitos='6623',
                tipo_pago='Simulado',
                detalle=f'Simulador: {estado}',
            ), 'simulador')
        return redirect('comprobante', codigo=transaccion.codigo)

    return render(request, 'pagos/simulador.html', {'transaccion': transaccion})


# ---------------------------------------------------------------------------
# Split de Pagos: el comercio conecta su cuenta de Mercado Pago
# ---------------------------------------------------------------------------

@login_required
@require_POST
def mp_conectar(request):
    if not es_comercio(request.user):
        return redirect('panel')
    if not mp_marketplace.habilitado():
        messages.error(request, 'La conexión con Mercado Pago aún no está disponible.')
        return redirect('mis_proveedores')
    return redirect(mp_marketplace.iniciar_autorizacion(request))


@login_required
@require_http_methods(['GET'])
def mp_conectado(request):
    if not es_comercio(request.user):
        return redirect('panel')
    if request.GET.get('error'):
        request.session.pop(mp_marketplace.SESION, None)
        messages.error(request, 'No se conectó tu cuenta: cancelaste o rechazaste la autorización.')
        return redirect('mis_proveedores')
    try:
        cuenta = mp_marketplace.completar_autorizacion(
            request, request.user, request.GET.get('code', ''), request.GET.get('state', '')
        )
    except mp_marketplace.ErrorConexion as exc:
        messages.error(request, str(exc))
    else:
        servicios.registrar_evento('mp_conectado', proveedor='mercadopago',
                                   datos={'comercio': request.user.pk, 'mp_user_id': cuenta.mp_user_id})
        messages.success(request, 'Tu cuenta de Mercado Pago quedó conectada. Los pagos te llegarán directo.')
    return redirect('mis_proveedores')


@login_required
@require_POST
def mp_desconectar(request):
    if es_comercio(request.user):
        mp_marketplace.desconectar(request.user)
        messages.success(request, 'Desconectaste tu cuenta de Mercado Pago. Los nuevos pagos los recibe NovaPay y se te liquidan.')
    return redirect('mis_proveedores')

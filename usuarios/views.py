import hashlib

from django.core.cache import cache
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib import messages
from django.db.models import Sum, Count
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from .forms import (
    RegistroComercioForm,
    PreferenciasLiquidacionForm
)

from . import verificacion
from .models import RegistroPendiente, Usuario
from django.conf import settings
from django.db import transaction

from pagos import proveedores
from pagos.models import EnlacePago, Transaccion, comision_texto
from pagos.servicios import saldo_por_liquidar


def es_administrador(usuario):
    return usuario.is_authenticated and (
        usuario.is_superuser or usuario.rol == 'administrador'
    )


SESION_REGISTRO = 'registro_pendiente_id'


def registro(request):
    if not getattr(settings, 'NOVAPAY_VERIFICAR_CORREO', False):
        return registro_directo(request)

    if not verificacion.correo_configurado():
        messages.error(
            request,
            'El registro está deshabilitado temporalmente. Contacta al administrador de NovaPay.'
        )
        return render(request, 'registro.html', {'form': RegistroComercioForm(), 'registro_cerrado': True})

    if request.method == 'POST':
        form = RegistroComercioForm(request.POST)

        if form.is_valid():
            try:
                pendiente = verificacion.iniciar_registro(form)
            except verificacion.ErrorVerificacion as exc:
                messages.error(request, str(exc))
            else:
                request.session[SESION_REGISTRO] = pendiente.pk
                messages.success(
                    request,
                    f'Te enviamos un código de 6 dígitos a {pendiente.email}.'
                )
                return redirect('verificar_registro')
    else:
        form = RegistroComercioForm()

    return render(request, 'registro.html', {'form': form})


def registro_directo(request):
    """Registro sin código: la cuenta se crea al enviar el formulario y queda en revisión."""
    if request.method == 'POST':
        form = RegistroComercioForm(request.POST)

        if form.is_valid():
            usuario = form.save()
            transaction.on_commit(lambda: verificacion.cuenta_creada(usuario.pk))
            login(request, usuario, backend='django.contrib.auth.backends.ModelBackend')
            messages.success(
                request,
                'Tu cuenta fue creada. Un administrador revisará tu comercio antes de que puedas cobrar.'
            )
            return redirect('panel')
    else:
        form = RegistroComercioForm()

    return render(request, 'registro.html', {'form': form, 'sin_verificacion': True})


@require_http_methods(['GET', 'POST'])
def verificar_registro(request):
    if not getattr(settings, 'NOVAPAY_VERIFICAR_CORREO', False):
        return redirect('registro')

    pendiente_id = request.session.get(SESION_REGISTRO)
    pendiente = RegistroPendiente.objects.filter(pk=pendiente_id).first() if pendiente_id else None

    if pendiente is None:
        messages.error(request, 'Completa el formulario de registro para recibir tu código.')
        return redirect('registro')

    if request.method == 'POST':
        try:
            if request.POST.get('accion') == 'reenviar':
                verificacion.reenviar_codigo(pendiente)
                messages.success(request, f'Te enviamos un código nuevo a {pendiente.email}.')
                return redirect('verificar_registro')

            usuario = verificacion.validar_codigo(pendiente.pk, request.POST.get('codigo'))
        except verificacion.ErrorVerificacion as exc:
            messages.error(request, str(exc))
            return redirect('verificar_registro')

        request.session.pop(SESION_REGISTRO, None)
        login(request, usuario, backend='django.contrib.auth.backends.ModelBackend')
        messages.success(
            request,
            'Tu cuenta fue creada. Un administrador revisará tu comercio antes de que puedas cobrar.'
        )
        return redirect('panel')

    return render(request, 'usuarios/verificar_registro.html', {'pendiente': pendiente})


MAX_INTENTOS_LOGIN = 5
MINUTOS_BLOQUEO_LOGIN = 15


def _clave_intentos(email):
    return 'novapay:login:' + hashlib.sha256(email.encode()).hexdigest()


def iniciar_sesion(request):
    email = ''
    if request.method == 'POST':
        email = request.POST.get('email', '').strip().lower()
        password = request.POST.get('password', '')
        clave = _clave_intentos(email)
        enlace_reset = f'<a href="{reverse("password_reset")}">restablece tu contraseña</a>'

        if cache.get(clave, 0) >= MAX_INTENTOS_LOGIN:
            messages.error(request, mark_safe(
                f'Demasiados intentos fallidos. Espera {MINUTOS_BLOQUEO_LOGIN} minutos o {enlace_reset}.'
            ))
            return render(request, 'login.html', {'next': request.POST.get('next', ''), 'email': email})

        usuario = authenticate(
            request,
            email=email,
            password=password
        )

        if usuario is not None:
            cache.delete(clave)
            login(request, usuario)

            messages.success(
                request,
                'Bienvenido a NovaPay.'
            )

            # Vuelve a la página que pidió el login, solo si es de este sitio
            destino = request.POST.get('next') or request.GET.get('next')
            if destino and url_has_allowed_host_and_scheme(
                destino,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(destino)

            return redirect('panel')

        if cache.add(clave, 1, MINUTOS_BLOQUEO_LOGIN * 60) is False:
            try:
                cache.incr(clave)
            except ValueError:
                cache.set(clave, 1, MINUTOS_BLOQUEO_LOGIN * 60)

        restantes = MAX_INTENTOS_LOGIN - cache.get(clave, 0)
        aviso = f' Te queda{"n" if restantes != 1 else ""} {restantes} intento{"s" if restantes != 1 else ""}.' if 0 < restantes <= 2 else ''
        messages.error(request, mark_safe(
            f'El correo o la contraseña están incorrectos.{escape(aviso)} '
            f'¿La olvidaste? <a href="{reverse("password_reset")}">Restablécela aquí</a>.'
        ))

    return render(
        request,
        'login.html',
        {'next': request.POST.get('next') or request.GET.get('next', ''), 'email': email}
    )


@login_required
def panel(request):
    if es_administrador(request.user):
        return redirect('admin_panel')

    enlaces = EnlacePago.objects.filter(
        comercio=request.user
    )

    transacciones = Transaccion.objects.filter(
        enlace__comercio=request.user
    )

    aprobadas = transacciones.filter(
        estado=Transaccion.Estados.APROBADA
    )

    # Se agrupa por moneda: no se pueden sumar CLP y USD entre sí
    totales_por_moneda = list(
        aprobadas.values('moneda').annotate(
            cantidad=Count('id'),
            total_comisiones=Sum('comision'),
            total_comercio=Sum('monto_comercio'),
            total_procesado=Sum('monto'),
        ).order_by('moneda')
    )

    usuario = request.user
    tiene_abono = usuario.tiene_cuenta_bancaria or usuario.tiene_billetera
    total_enlaces = enlaces.count()
    total_aprobadas = aprobadas.count()

    # Guía de primeros pasos: se muestra hasta que el comercio completa todo
    pasos = [
        {
            'titulo': 'Cuenta aprobada',
            'texto': 'Revisamos tus datos para que puedas cobrar. Te avisamos por correo.'
                     if not usuario.aprobado else 'Ya puedes crear cobros y recibir pagos.',
            'hecho': usuario.aprobado,
        },
        {
            'titulo': 'Dinos dónde transferirte',
            'texto': 'Tu cuenta bancaria o billetera: ahí te enviamos lo que vendas.',
            'hecho': tiene_abono,
            'url': reverse('preferencias_liquidacion'),
            'boton': 'Agregar datos de abono',
        },
        {
            'titulo': 'Crea tu primer cobro',
            'texto': 'Escribe qué vendes y el monto. Te damos un link y un QR.',
            'hecho': total_enlaces > 0,
            'url': reverse('crear_enlace'),
            'boton': 'Crear cobro',
            'bloqueado': not usuario.aprobado,
        },
        {
            'titulo': 'Recibe tu primer pago',
            'texto': 'Envía el link por WhatsApp o muestra el QR. Verás el pago aquí apenas se apruebe.',
            'hecho': total_aprobadas > 0,
            'url': reverse('mis_enlaces'),
            'boton': 'Compartir un cobro',
            'bloqueado': total_enlaces == 0,
        },
    ]
    pasos_hechos = sum(1 for p in pasos if p['hecho'])

    contexto = {
        'pasos': pasos,
        'pasos_hechos': pasos_hechos,
        'pasos_total': len(pasos),
        'pasos_porcentaje': round(pasos_hechos * 100 / len(pasos)),
        'tiene_abono': tiene_abono,
        'total_enlaces': total_enlaces,

        'enlaces_pendientes': enlaces.filter(
            estado=EnlacePago.Estados.PENDIENTE
        ).count(),

        'total_transacciones': transacciones.count(),

        'transacciones_aprobadas': total_aprobadas,

        'totales_por_moneda': totales_por_moneda,

        'saldo_por_liquidar': sorted(
            (fila['moneda'], fila['total'])
            for fila in saldo_por_liquidar(request.user)
            .values('moneda').annotate(total=Sum('monto_comercio'))
        ),

        'comision_porcentaje': comision_texto(),

        'proveedores_activos': proveedores.disponibles(),

        'comercio_aprobado': request.user.aprobado,

        'ultimos_enlaces': enlaces.order_by('-creado')[:5],

        'ultimas_transacciones': transacciones.select_related('enlace').order_by('-creado')[:6],
    }
    contexto.update(_monedas_y_medios(usuario, transacciones, aprobadas))

    return render(request, 'panel.html', contexto)


CLAVE_DOLAR_FALLO = 'novapay:dolar:fallo'


def _dolar_del_dia():
    """Dólar de referencia (en caché 1 hora). Si el servicio no responde, no se reintenta por 5 minutos."""
    from pagos.views import obtener_dolar
    if cache.get(CLAVE_DOLAR_FALLO):
        return None, None
    try:
        return obtener_dolar()
    except Exception:
        cache.set(CLAVE_DOLAR_FALLO, 1, 300)
        return None, None


def _destino_abono(usuario, moneda):
    """A dónde se transfiere lo vendido en esa moneda (misma regla que Usuario.datos_abono)."""
    if moneda != 'USDT' and usuario.tiene_cuenta_bancaria:
        return {
            'tipo': 'banco',
            'texto': f'{usuario.get_banco_display()} · {usuario.get_tipo_cuenta_display()} '
                     f'terminada en {usuario.numero_cuenta[-4:]}',
        }
    if usuario.tiene_billetera:
        direccion = usuario.billetera_cripto
        return {
            'tipo': 'billetera',
            'texto': f'{usuario.get_red_cripto_display()} {direccion[:6]}…{direccion[-4:]}, '
                     f'recibes el equivalente en {usuario.criptomoneda_preferida}',
        }
    return None


def _monedas_y_medios(usuario, transacciones, aprobadas):
    """Cambio de divisas, cómo pagan los clientes y en qué moneda recibe el comercio."""
    from pagos.models import EnlacePago

    tasa, fecha_tasa = _dolar_del_dia()
    if fecha_tasa and len(str(fecha_tasa)) >= 10 and str(fecha_tasa)[4] == '-':   # «2026-11-30T03:00…» → 30/11/2026
        anio, mes, dia = str(fecha_tasa)[:10].split('-')
        fecha_tasa = f'{dia}/{mes}/{anio}'

    # Cómo pagan sus clientes: pagos aprobados por medio de pago
    conteo = {}
    for fila in aprobadas.values('proveedor', 'metodo', 'moneda_cobro').annotate(cantidad=Count('id')):
        proveedor = proveedores.obtener_cualquiera(fila['proveedor'])
        nombre = proveedor.nombre if proveedor else (
            dict(Transaccion.Metodos.choices).get(fila['metodo']) or 'Otro medio')
        medio = conteo.setdefault(nombre, {'nombre': nombre, 'cantidad': 0, 'monedas': set()})
        medio['cantidad'] += fila['cantidad']
        medio['monedas'].add(fila['moneda_cobro'] or 'CLP')
    total = sum(m['cantidad'] for m in conteo.values())
    medios_uso = sorted(conteo.values(), key=lambda m: -m['cantidad'])
    for medio in medios_uso:
        medio['porcentaje'] = round(medio['cantidad'] * 100 / total)
        medio['ancho'] = max(2, medio['porcentaje'])
        medio['monedas'] = ', '.join(sorted(medio['monedas']))

    # Medios que sus clientes pueden usar hoy, según la moneda en que se paga
    medios_pesos, medios_cripto = [], []
    for proveedor in proveedores.disponibles():
        item = {'nombre': proveedor.nombre, 'descripcion': proveedor.descripcion, 'moneda': proveedor.moneda_cobro}
        (medios_pesos if proveedor.moneda_cobro == 'CLP' else medios_cripto).append(item)

    monedas = dict(EnlacePago.Monedas.choices)
    recepcion = [
        {'moneda': codigo, 'nombre': monedas[codigo], 'destino': _destino_abono(usuario, codigo)}
        for codigo in ('CLP', 'USD')
    ]

    return {
        'dolar_tasa': tasa,
        'dolar_fecha': fecha_tasa,
        'medios_uso': medios_uso,
        'medios_uso_total': total,
        'medios_pesos': medios_pesos,
        'medios_cripto': medios_cripto,
        'conversiones': transacciones.exclude(tasa_cambio=None).exclude(monto_cobrado=None)
                                     .select_related('enlace').order_by('-creado')[:4],
        'recepcion': recepcion,
        'modalidad_recepcion': usuario.get_modalidad_liquidacion_display(),
    }


@login_required
def preferencias_liquidacion(request):

    if request.user.rol != 'comercio':
        return redirect('panel')

    if request.method == 'POST':
        form = PreferenciasLiquidacionForm(
            request.POST,
            instance=request.user
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                'Tus datos de abono quedaron guardados.'
            )

            return redirect('preferencias_liquidacion')

    else:
        form = PreferenciasLiquidacionForm(
            instance=request.user
        )

    return render(
        request,
        'usuarios/preferencias_liquidacion.html',
        {'form': form, 'comision': comision_texto()}
    )


@user_passes_test(es_administrador, login_url='login')
def admin_panel(request):
    from datetime import timedelta
    from django.utils import timezone
    from pagos.models import EventoPago, Liquidacion
    from pagos import servicios

    if request.method == 'POST':
        return _accion_admin(request)

    comercios = Usuario.objects.filter(rol='comercio').order_by('-date_joined')
    aprobadas = Transaccion.objects.filter(estado=Transaccion.Estados.APROBADA, es_prueba=False)
    hace_30 = timezone.now() - timedelta(days=30)

    def por_moneda(qs):
        return list(
            qs.values('moneda').annotate(
                cantidad=Count('id'),
                volumen=Sum('monto'),
                comisiones=Sum('comision'),
                para_comercios=Sum('monto_comercio'),
            ).order_by('moneda')
        )

    saldo_por_comercio = []
    for comercio in comercios.filter(aprobado=True):
        filas = list(
            servicios.saldo_por_liquidar(comercio).values('moneda').annotate(total=Sum('monto_comercio'))
        )
        if filas:
            saldo_por_comercio.append({'comercio': comercio, 'saldos': filas})

    comercios_pendientes = comercios.filter(aprobado=False, is_active=True)
    pagos_en_revision = Transaccion.objects.filter(requiere_revision=True).select_related('enlace__comercio')[:20]
    liquidaciones_pendientes = Liquidacion.objects.filter(
        estado=Liquidacion.Estados.PENDIENTE).select_related('comercio')
    reembolsos_en_proceso = Transaccion.objects.filter(reembolso_en_proceso=True).count()

    # Lista de comercios con búsqueda y filtro
    from django.db.models import Q
    busqueda = request.GET.get('q', '').strip()
    filtro = request.GET.get('filtro', '')
    listado = comercios
    if busqueda:
        listado = listado.filter(
            Q(nombre_comercio__icontains=busqueda) | Q(email__icontains=busqueda) | Q(rut__icontains=busqueda))
    if filtro == 'revision':
        listado = listado.filter(aprobado=False, is_active=True)
    elif filtro == 'aprobados':
        listado = listado.filter(aprobado=True, is_active=True)
    elif filtro == 'inactivos':
        listado = listado.filter(is_active=False)

    tareas = [
        {'cantidad': len(comercios_pendientes), 'titulo': 'Comercios por aprobar',
         'texto': 'Revisa sus datos y apruébalos para que puedan cobrar.', 'ancla': '#por-aprobar', 'icono': 'usuario', 'accion': 'Revisar comercios'},
        {'cantidad': len(pagos_en_revision), 'titulo': 'Pagos en revisión',
         'texto': 'Pagos con algo raro: monto distinto, pago tardío o duplicado.', 'ancla': '#revision', 'icono': 'revision', 'accion': 'Revisar pagos'},
        {'cantidad': len(liquidaciones_pendientes), 'titulo': 'Transferencias por hacer',
         'texto': 'Liquidaciones generadas que falta transferir al comercio.', 'ancla': '#por-transferir', 'icono': 'transferir', 'accion': 'Transferir'},
        {'cantidad': len(saldo_por_comercio), 'titulo': 'Saldos por liquidar',
         'texto': 'Comercios con pagos aprobados que aún no se liquidan.', 'ancla': '#por-liquidar', 'icono': 'dinero', 'accion': 'Liquidar'},
    ]

    contexto = {
        'tareas': tareas,
        'tareas_total': sum(t['cantidad'] for t in tareas) + reembolsos_en_proceso,
        'pendientes_dinero': len(liquidaciones_pendientes) + len(saldo_por_comercio),
        'comercios': listado[:50],
        'busqueda': busqueda,
        'filtro': filtro,
        'total_comercios': comercios.count(),
        'comercios_pendientes': comercios_pendientes,
        'total_administradores': Usuario.objects.filter(rol='administrador').count(),
        'totales_historicos': por_moneda(aprobadas),
        'totales_30_dias': por_moneda(aprobadas.filter(autorizado__gte=hace_30)),
        'pagos_en_revision': pagos_en_revision,
        'reembolsos_en_proceso': reembolsos_en_proceso,
        'usdt_sin_cobro': EventoPago.objects.filter(tipo__in=['usdt_sin_cobro', 'cripto_sin_cobro']).count(),
        'liquidaciones_pendientes': liquidaciones_pendientes,
        'comercios_activos': comercios.filter(aprobado=True, is_active=True).count(),
        'saldo_por_comercio': saldo_por_comercio,
        'ultimas_transacciones': Transaccion.objects.select_related('enlace__comercio').order_by('-creado')[:15],
        'proveedores': [(p, proveedores.obtener(p.clave) is not None) for p in proveedores.todos() if p.clave != 'simulador'],
        'comision_porcentaje': comision_texto(),
    }
    from .tablero import datos_tablero
    contexto.update(datos_tablero())
    contexto['enlace_por_aprobar'] = '#por-aprobar'

    return render(request, 'admin_panel.html', contexto)


def _accion_admin(request):
    from django.utils import timezone
    from pagos import servicios

    accion = request.POST.get('accion')

    if accion == 'link_clave':
        usuario = Usuario.objects.filter(email=request.POST.get('email', '').strip().lower()).first()
        if usuario is None:
            messages.error(request, 'No existe una cuenta con ese correo.')
        else:
            from .restablecer import link_restablecer
            messages.success(request, mark_safe(
                f'Link para que <strong>{escape(usuario.email)}</strong> cree una contraseña nueva '
                f'(sirve una vez, vence en 24 horas). Envíaselo por WhatsApp o correo:<br>'
                f'<input type="text" class="campo mt" readonly data-seleccionar '
                f'value="{escape(link_restablecer(request, usuario))}">'
            ))
        return redirect('admin_panel')

    if accion == 'marcar_transferida':
        from pagos.models import Liquidacion
        liquidacion = Liquidacion.objects.filter(pk=request.POST.get('liquidacion')).first()
        referencia = ' '.join(request.POST.get('referencia', '').split())
        if liquidacion is None:
            messages.error(request, 'Liquidación no encontrada.')
        elif not referencia:
            messages.error(request, 'Ingresa el número o comprobante de la transferencia.')
        elif servicios.marcar_liquidacion_pagada(liquidacion.pk, referencia):
            messages.success(request, f'Liquidación de {liquidacion.monto} {liquidacion.moneda} marcada como transferida. Se avisó al comercio por correo.')
        else:
            messages.info(request, 'Esa liquidación ya no estaba pendiente.')
        return redirect('admin_panel')

    comercio = Usuario.objects.filter(pk=request.POST.get('comercio'), rol='comercio').first()
    if comercio is None:
        messages.error(request, 'Comercio no encontrado.')
        return redirect('admin_panel')

    if accion == 'aprobar' and not comercio.aprobado:
        comercio.aprobado = True
        comercio.aprobado_en = timezone.now()
        comercio.save(update_fields=['aprobado', 'aprobado_en'])
        verificacion.avisar_aprobacion(comercio)
        messages.success(request, f'{comercio.nombre_comercio or comercio.email} fue aprobado y ya puede cobrar.')
    elif accion == 'suspender' and comercio.aprobado:
        comercio.aprobado = False
        comercio.save(update_fields=['aprobado'])
        messages.success(request, f'{comercio.nombre_comercio or comercio.email} fue suspendido: ya no puede cobrar.')
    elif accion == 'liquidar':
        creadas = servicios.generar_liquidaciones(comercio)
        if creadas:
            detalle = ', '.join(f'{l.monto} {l.moneda}' for l in creadas)
            messages.success(
                request,
                f'Liquidación generada para {comercio.nombre_comercio or comercio.email}: {detalle}. '
                'Transfiere a los datos que aparecen en "Liquidaciones por transferir" y márcala ahí.'
            )
        else:
            messages.info(request, 'Ese comercio no tiene saldo por liquidar.')
    return redirect('admin_panel')


@require_POST
def cerrar_sesion(request):
    logout(request)

    messages.success(
        request,
        'Sesión cerrada correctamente.'
    )

    return redirect('inicio')
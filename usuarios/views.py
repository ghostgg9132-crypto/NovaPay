from django.shortcuts import render, redirect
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
from pagos.models import EnlacePago, Transaccion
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
            transaction.on_commit(lambda: verificacion.avisar_administradores(usuario.pk))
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


def iniciar_sesion(request):
    if request.method == 'POST':
        email = request.POST.get('email', '').strip().lower()
        password = request.POST.get('password', '')

        usuario = authenticate(
            request,
            email=email,
            password=password
        )

        if usuario is not None:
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

        messages.error(
            request,
            'Correo o contraseña incorrectos.'
        )

    return render(
        request,
        'login.html',
        {'next': request.GET.get('next', '')}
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

    contexto = {
        'total_enlaces': enlaces.count(),

        'enlaces_pendientes': enlaces.filter(
            estado=EnlacePago.Estados.PENDIENTE
        ).count(),

        'total_transacciones': transacciones.count(),

        'transacciones_aprobadas': aprobadas.count(),

        'totales_por_moneda': totales_por_moneda,

        'saldo_por_liquidar': sorted(
            (fila['moneda'], fila['total'])
            for fila in saldo_por_liquidar(request.user)
            .values('moneda').annotate(total=Sum('monto_comercio'))
        ),

        'comision_porcentaje': settings.NOVAPAY_COMISION_PORCENTAJE.rstrip('0').rstrip('.'),

        'proveedores_activos': proveedores.disponibles(),

        'comercio_aprobado': request.user.aprobado,

        'ultimos_enlaces': enlaces.order_by('-creado')[:5],

        'ultimas_transacciones': transacciones.select_related('enlace').order_by('-creado')[:6],
    }

    return render(request, 'panel.html', contexto)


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
                'Tus preferencias de recepción fueron actualizadas.'
            )

            return redirect('preferencias_liquidacion')

    else:
        form = PreferenciasLiquidacionForm(
            instance=request.user
        )

    return render(
        request,
        'usuarios/preferencias_liquidacion.html',
        {'form': form}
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

    contexto = {
        'comercios': comercios[:50],
        'total_comercios': comercios.count(),
        'comercios_pendientes': comercios.filter(aprobado=False, is_active=True),
        'total_administradores': Usuario.objects.filter(rol='administrador').count(),
        'totales_historicos': por_moneda(aprobadas),
        'totales_30_dias': por_moneda(aprobadas.filter(autorizado__gte=hace_30)),
        'pagos_en_revision': Transaccion.objects.filter(requiere_revision=True).select_related('enlace__comercio')[:20],
        'reembolsos_en_proceso': Transaccion.objects.filter(reembolso_en_proceso=True).count(),
        'usdt_sin_cobro': EventoPago.objects.filter(tipo='usdt_sin_cobro').count(),
        'liquidaciones_pendientes': Liquidacion.objects.filter(estado=Liquidacion.Estados.PENDIENTE).select_related('comercio'),
        'saldo_por_comercio': saldo_por_comercio,
        'ultimas_transacciones': Transaccion.objects.select_related('enlace__comercio').order_by('-creado')[:15],
        'proveedores': [(p, proveedores.obtener(p.clave) is not None) for p in proveedores.todos() if p.clave != 'simulador'],
        'comision_porcentaje': settings.NOVAPAY_COMISION_PORCENTAJE.rstrip('0').rstrip('.'),
    }

    return render(request, 'admin_panel.html', contexto)


def _accion_admin(request):
    from django.utils import timezone
    from pagos import servicios

    accion = request.POST.get('accion')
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
                'Transfiere y márcala como transferida en /admin → Liquidaciones.'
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
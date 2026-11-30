"""Datos del tablero de administración: ingresos por día, medios de pago, estados y comercios.

Los gráficos se dibujan en el servidor como SVG (sin JavaScript ni estilos en línea),
así que aquí también se calcula la geometría de cada barra.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from pagos import proveedores
from pagos.models import Transaccion

DIAS = 30

# Lienzo del gráfico de ingresos (unidades del viewBox del SVG)
ANCHO, ALTO = 600, 180
MARGEN_SUP, MARGEN_INF = 14, 22


def _n(valor):
    """Número para atributos SVG: siempre con punto decimal, sin formato regional."""
    return f'{valor:.2f}'.rstrip('0').rstrip('.')


def _variacion(actual, anterior):
    """Cambio porcentual contra el período anterior (None si no hay base para comparar)."""
    if not anterior:
        return None
    return round(float((Decimal(actual) - Decimal(anterior)) * 100 / Decimal(anterior)))


def _nombre_medio(clave):
    proveedor = proveedores.obtener_cualquiera(clave)
    return proveedor.nombre if proveedor else (clave or 'Otro')


def _serie_diaria(filas, moneda, dias):
    """Barras del gráfico de ingresos para una moneda: una por día, con su geometría."""
    por_dia = {f['dia']: f for f in filas if f['moneda'] == moneda}
    maximo = max((f['total'] for f in por_dia.values()), default=0) or 1
    alto_util = ALTO - MARGEN_SUP - MARGEN_INF
    paso = ANCHO / len(dias)
    ancho_barra = max(paso - 4, 2)          # 4 unidades de separación entre barras
    barras = []
    for i, dia in enumerate(dias):
        fila = por_dia.get(dia)
        total = fila['total'] if fila else Decimal('0')
        alto = float(total) / float(maximo) * alto_util if total else 0
        if total and alto < 3:
            alto = 3                            # un día con ventas siempre se ve
        barras.append({
            'dia': dia,
            'total': total,
            'comision': fila['comision'] if fila else Decimal('0'),
            'cantidad': fila['cantidad'] if fila else 0,
            'x': _n(i * paso + 2),
            'y': _n(ALTO - MARGEN_INF - alto),
            'ancho': _n(ancho_barra),
            'alto': _n(alto) if alto else '',
            'hit_x': _n(i * paso),
            'hit_ancho': _n(paso),
            'etiqueta': i in (0, len(dias) // 2, len(dias) - 1),
            'etiqueta_x': _n(i * paso + paso / 2),
        })
    return {
        'moneda': moneda,
        'barras': barras,
        'maximo': maximo,
        'total': sum(b['total'] for b in barras),
        'comisiones': sum(b['comision'] for b in barras),
        'pagos': sum(b['cantidad'] for b in barras),
        'linea_base': ALTO - MARGEN_INF,
        'linea_max': MARGEN_SUP,
        'ancho': ANCHO,
        'alto': ALTO,
        'etiqueta_y': ALTO - 6,
    }


def tareas_registros():
    """Pendientes del panel de administrador (Django), con enlace a la lista ya filtrada."""
    from django.urls import reverse
    from pagos.models import EventoPago, Liquidacion
    from .models import Usuario

    def lista(modelo, filtro):
        return reverse(f'admin:{modelo}_changelist') + filtro

    return [
        {'cantidad': Usuario.objects.filter(rol='comercio', aprobado=False, is_active=True).count(),
         'titulo': 'Comercios por aprobar', 'texto': 'Usa la acción «Aprobar comercios».',
         'icono': 'usuario', 'accion': 'Ver comercios', 'ancla': lista('usuarios_usuario', '?aprobado__exact=0&rol__exact=comercio')},
        {'cantidad': Transaccion.objects.filter(requiere_revision=True).count(),
         'titulo': 'Pagos en revisión', 'texto': 'Ábrelos, resuelve y usa «Marcar como revisada».',
         'icono': 'revision', 'accion': 'Ver pagos', 'ancla': lista('pagos_transaccion', '?requiere_revision__exact=1')},
        {'cantidad': Transaccion.objects.filter(reembolso_en_proceso=True).count(),
         'titulo': 'Reembolsos sin confirmar', 'texto': 'Verifica en el proveedor y usa «Confirmar reembolso».',
         'icono': 'transferir', 'accion': 'Ver reembolsos', 'ancla': lista('pagos_transaccion', '?reembolso_en_proceso__exact=1')},
        {'cantidad': Liquidacion.objects.filter(estado=Liquidacion.Estados.PENDIENTE).count(),
         'titulo': 'Liquidaciones por transferir', 'texto': 'Transfiere y usa «Marcar como transferida».',
         'icono': 'dinero', 'accion': 'Ver liquidaciones', 'ancla': lista('pagos_liquidacion', '?estado__exact=pendiente')},
        {'cantidad': EventoPago.objects.filter(tipo__in=['usdt_sin_cobro', 'cripto_sin_cobro']).count(),
         'titulo': 'Cripto sin cobro asociado', 'texto': 'Transferencias que no calzan con ningún cobro.',
         'icono': 'alerta', 'accion': 'Ver eventos', 'ancla': lista('pagos_eventopago', '?tipo__in=usdt_sin_cobro,cripto_sin_cobro')},
    ]


def datos_tablero():
    ahora = timezone.now()
    tz = timezone.get_current_timezone()
    hoy = timezone.localdate()
    dias = [hoy - timedelta(days=DIAS - 1 - i) for i in range(DIAS)]
    desde = ahora - timedelta(days=DIAS)
    desde_anterior = ahora - timedelta(days=DIAS * 2)

    reales = Transaccion.objects.filter(es_prueba=False)
    aprobadas = reales.filter(estado=Transaccion.Estados.APROBADA).annotate(
        fecha=Coalesce('autorizado', 'creado'))
    aprob_30 = aprobadas.filter(fecha__gte=desde)
    aprob_ant = aprobadas.filter(fecha__gte=desde_anterior, fecha__lt=desde)

    # Ingresos por día y moneda
    filas = list(
        aprob_30.annotate(dia=TruncDate('fecha', tzinfo=tz))
        .values('dia', 'moneda')
        .annotate(total=Sum('monto'), comision=Sum('comision'), cantidad=Count('id'))
    )
    monedas = sorted({f['moneda'] for f in filas}, key=lambda m: (m != 'CLP', m)) or ['CLP']
    series = [_serie_diaria(filas, m, dias) for m in monedas]

    # Indicadores por moneda con comparación contra los 30 días anteriores
    anterior = {f['moneda']: f for f in aprob_ant.values('moneda').annotate(
        total=Sum('monto'), comision=Sum('comision'), cantidad=Count('id'))}
    indicadores = []
    for serie in series:
        previo = anterior.get(serie['moneda'], {})
        indicadores.append({
            'moneda': serie['moneda'],
            'volumen': serie['total'],
            'volumen_var': _variacion(serie['total'], previo.get('total')),
            'comisiones': serie['comisiones'],
            'comisiones_var': _variacion(serie['comisiones'], previo.get('comision')),
            'pagos': serie['pagos'],
        })

    # Estado de los intentos de pago de los últimos 30 días
    conteo = {f['estado']: f['n'] for f in reales.filter(creado__gte=desde).values('estado').annotate(n=Count('id'))}
    total_intentos = sum(conteo.values())
    orden_estados = [
        ('aprobada', 'Aprobados', 'ok'),
        ('pendiente', 'Pendientes', 'alerta'),
        ('rechazada', 'Rechazados', 'error'),
        ('anulada', 'Anulados', 'neutro'),
        ('reembolsada', 'Reembolsados', 'info'),
    ]
    estados = [{
        'clave': clave, 'nombre': nombre, 'tono': tono, 'cantidad': conteo.get(clave, 0),
        'porcentaje': round(conteo.get(clave, 0) * 100 / total_intentos) if total_intentos else 0,
    } for clave, nombre, tono in orden_estados]
    # Posición de cada tramo en la barra apilada (0-100), con 0,6 de separación entre tramos
    inicio = 0.0
    for estado in estados:
        ancho = estado['cantidad'] * 100 / total_intentos if total_intentos else 0
        estado['x'] = _n(inicio)
        estado['ancho'] = _n(max(ancho - 0.6, 0))
        inicio += ancho
    cerrados = conteo.get('aprobada', 0) + conteo.get('rechazada', 0) + conteo.get('anulada', 0)
    tasa_aprobacion = round(conteo.get('aprobada', 0) * 100 / cerrados) if cerrados else None

    # Medios de pago más usados (pagos aprobados en 30 días)
    medios_filas = list(aprob_30.values('proveedor').annotate(n=Count('id')).order_by('-n'))
    total_medios = sum(f['n'] for f in medios_filas)
    medios = [{
        'nombre': _nombre_medio(f['proveedor']),
        'cantidad': f['n'],
        'porcentaje': round(f['n'] * 100 / total_medios) if total_medios else 0,
    } for f in medios_filas[:6]]
    otros = sum(f['n'] for f in medios_filas[6:])
    if otros:
        medios.append({'nombre': 'Otros', 'cantidad': otros,
                       'porcentaje': round(otros * 100 / total_medios)})
    for medio in medios:
        medio['ancho'] = max(medio['porcentaje'], 2)

    # Comercios que más venden en 30 días
    top = list(
        aprob_30.values('enlace__comercio__nombre_comercio', 'enlace__comercio__email', 'moneda')
        .annotate(total=Sum('monto'), cantidad=Count('id'))
        .order_by('-total')[:5]
    )
    maximo_top = max((t['total'] for t in top), default=0) or 1
    for t in top:
        t['nombre'] = t['enlace__comercio__nombre_comercio'] or t['enlace__comercio__email']
        t['ancho'] = max(round(float(t['total']) * 100 / float(maximo_top)), 2)

    from .models import Usuario
    comercios = Usuario.objects.filter(rol='comercio')

    return {
        'total_comercios': comercios.count(),
        'comercios_activos': comercios.filter(aprobado=True, is_active=True).count(),
        'comercios_por_aprobar': comercios.filter(aprobado=False, is_active=True).count(),
        'series': series,
        'indicadores': indicadores,
        'estados': estados,
        'total_intentos': total_intentos,
        'tasa_aprobacion': tasa_aprobacion,
        'medios_uso': medios,
        'top_comercios': top,
        'dias_tablero': DIAS,
    }

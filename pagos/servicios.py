"""Reglas de negocio de los pagos. Toda modificación de estado pasa por aquí."""
import logging
import math
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from config import correo
from django.db import transaction as db_transaction
from django.utils import timezone

from . import proveedores
from .models import EnlacePago, EventoPago, Liquidacion, Transaccion
from .proveedores import ErrorProveedor

logger = logging.getLogger('novapay.pagos')


class ErrorPago(Exception):
    """Error que se puede mostrar al usuario."""


def registrar_evento(tipo, transaccion=None, proveedor='', datos=None):
    try:
        return EventoPago.objects.create(
            transaccion=transaccion,
            proveedor=proveedor or (transaccion.proveedor if transaccion else ''),
            tipo=tipo,
            datos=_serializable(datos or {}),
        )
    except Exception:  # la auditoría nunca debe botar un pago
        logger.exception('No se pudo registrar el evento %s', tipo)


def _serializable(valor):
    if isinstance(valor, dict):
        return {str(k): _serializable(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_serializable(v) for v in valor]
    if isinstance(valor, (str, int, float, bool)) or valor is None:
        return valor
    return str(valor)


def nueva_orden_compra():
    # 26 caracteres como máximo (límite de Webpay), solo letras y números
    return 'NP' + uuid.uuid4().hex[:24].upper()


def monto_en_clp(enlace):
    """Devuelve (monto_clp_entero, tasa). Los proveedores chilenos cobran en CLP."""
    if enlace.moneda == EnlacePago.Monedas.CLP:
        return Decimal(math.ceil(enlace.monto)), None
    tasa = _dolar()
    return Decimal(math.ceil(enlace.monto * tasa)), tasa


def _dolar():
    from .views import obtener_dolar  # import tardío para evitar ciclos

    try:
        tasa, _ = obtener_dolar()
    except Exception as exc:
        raise ErrorPago('No fue posible obtener el tipo de cambio del dólar. Intenta más tarde.') from exc

    if not (Decimal('300') <= tasa <= Decimal('3000')):
        logger.error('Dólar fuera de rango: %s', tasa)
        raise ErrorPago('El tipo de cambio no está disponible en este momento. Intenta más tarde.')
    return tasa


def monto_en_usdt(enlace):
    """Devuelve (monto_usdt con 2 decimales hacia arriba, tasa). 1 USDT ≈ 1 USD."""
    if enlace.moneda == EnlacePago.Monedas.USD:
        return Decimal(enlace.monto).quantize(Decimal('0.01'), rounding='ROUND_UP'), None
    tasa = _dolar()
    return (Decimal(enlace.monto) / tasa).quantize(Decimal('0.01'), rounding='ROUND_UP'), tasa


def monto_a_cobrar(enlace, proveedor):
    """Devuelve (monto, tasa, moneda) según la moneda en que cobra el proveedor."""
    if proveedor.moneda_cobro in ('USDT', 'USDC'):
        # Monedas estables: 1 USDT = 1 USDC ≈ 1 USD
        monto, tasa = monto_en_usdt(enlace)
        minimo = Decimal(str(getattr(settings, 'NOVAPAY_MONTO_MINIMO_USDT', 1)))
        if monto < minimo:
            raise ErrorPago(f'El monto mínimo para pagar con cripto es {minimo} {proveedor.moneda_cobro}.')
        return monto, tasa, proveedor.moneda_cobro

    if proveedor.moneda_cobro == 'BTC':
        dolares, tasa = monto_en_usdt(enlace)
        minimo = Decimal(str(getattr(settings, 'NOVAPAY_MONTO_MINIMO_BTC_USD', 5)))
        if dolares < minimo:
            raise ErrorPago(f'El monto mínimo para pagar con Bitcoin es {minimo} USD.')
        try:
            precio = proveedor.precio_usd()
        except ErrorProveedor as exc:
            raise ErrorPago('No fue posible obtener el precio del Bitcoin. Intenta más tarde.') from exc
        return proveedor.a_btc(dolares, precio), tasa, 'BTC'

    monto, tasa = monto_en_clp(enlace)
    minimo = Decimal(str(getattr(settings, 'NOVAPAY_MONTO_MINIMO_CLP', 50)))
    if monto < minimo:
        raise ErrorPago(f'El monto mínimo para pagar es ${minimo:,.0f} CLP.'.replace(',', '.'))
    return monto, tasa, 'CLP'


def iniciar_pago(enlace_id, clave_proveedor, email_pagador, url_retorno, url_notificacion,
                 nombre_pagador='', device_id=''):
    """Crea el intento de pago y lo registra en el proveedor.

    `nombre_pagador` y `device_id` no se guardan: solo se envían al proveedor
    (Mercado Pago los usa en su antifraude para aprobar más pagos legítimos).
    """
    proveedor = proveedores.obtener(clave_proveedor)
    if proveedor is None:
        raise ErrorPago('El medio de pago seleccionado no está disponible.')

    with db_transaction.atomic():
        enlace = EnlacePago.objects.select_for_update().select_related('comercio').get(pk=enlace_id)
        enlace.actualizar_expiracion()

        if not enlace.disponible_para_pago:
            raise ErrorPago('Este cobro ya no está disponible para pago.')

        if not enlace.comercio.puede_cobrar:
            raise ErrorPago('Este comercio no está habilitado para recibir pagos.')

        # Billetera propia: si ya hay un cobro abierto para este enlace y medio, se reutiliza
        # (no se gastan montos únicos ni direcciones de Bitcoin)
        if getattr(proveedor, 'billetera_propia', False):
            abierta = enlace.transacciones.filter(
                proveedor=proveedor.clave, estado=Transaccion.Estados.PENDIENTE, requiere_revision=False,
            ).order_by('-creado').first()
            if abierta and timezone.now() < proveedor.vence(abierta) - timedelta(minutes=10):
                return abierta, proveedor.iniciar(abierta, url_retorno, url_notificacion)

        monto_cobro, tasa, moneda_cobro = monto_a_cobrar(enlace, proveedor)

        transaccion = Transaccion.objects.create(
            enlace=enlace,
            monto=enlace.monto,
            moneda=enlace.moneda,
            porcentaje_comision=enlace.porcentaje_comision,
            monto_cobrado=monto_cobro,
            moneda_cobro=moneda_cobro,
            tasa_cambio=tasa,
            metodo=proveedor.metodo,
            proveedor=proveedor.clave,
            orden_compra=nueva_orden_compra(),
            email_pagador=email_pagador or '',
            es_prueba=bool(getattr(proveedor, 'es_prueba', True)),
        )

        # La billetera propia identifica cada pago por un monto único (USDT/USDC)
        # o por una dirección única (Bitcoin)
        if hasattr(proveedor, 'preparar_cobro'):
            try:
                proveedor.preparar_cobro(transaccion)
            except ErrorProveedor as exc:
                if exc.publico:
                    raise ErrorPago(str(exc)) from exc
                logger.warning('No se pudo preparar el cobro %s: %s', transaccion.orden_compra, exc)
                raise ErrorPago(
                    'Este medio de pago no está disponible en este momento. Elige otro o intenta más tarde.'
                ) from exc

    # La llamada al proveedor va fuera de la transacción de base de datos
    url_retorno = url_retorno.replace('__CODIGO__', str(transaccion.codigo))
    transaccion.nombre_pagador = nombre_pagador or ''
    transaccion.device_id = device_id or ''
    try:
        inicio = proveedor.iniciar(transaccion, url_retorno, url_notificacion)
    except ErrorProveedor as exc:
        transaccion.estado = Transaccion.Estados.RECHAZADA
        transaccion.detalle_estado = str(exc)[:255]
        transaccion.save(update_fields=['estado', 'detalle_estado'])
        registrar_evento('inicio_fallido', transaccion, datos={'error': str(exc), 'respuesta': exc.datos})
        raise ErrorPago('El proveedor de pagos no respondió. Intenta nuevamente en unos minutos.') from exc

    transaccion.token_proveedor = inicio.token
    transaccion.save(update_fields=['token_proveedor'])
    registrar_evento('inicio', transaccion, datos=inicio.datos)

    return transaccion, inicio


def aplicar_resultado(transaccion_id, resultado, origen):
    """Aplica el resultado informado por el proveedor. Es idempotente.

    `resultado` siempre debe venir de una consulta directa a la API del
    proveedor, nunca de parámetros enviados por el navegador.
    """
    reembolsar_duplicado = False

    with db_transaction.atomic():
        transaccion = (
            Transaccion.objects.select_for_update()
            .select_related('enlace')
            .get(pk=transaccion_id)
        )
        enlace = EnlacePago.objects.select_for_update().get(pk=transaccion.enlace_id)
        transaccion.enlace = enlace

        registrar_evento(f'resultado_{origen}', transaccion, datos={
            'estado': resultado.estado,
            'monto': resultado.monto,
            'orden_compra': resultado.orden_compra,
            'respuesta': resultado.datos,
        })

        orden_coincide = resultado.orden_compra == transaccion.orden_compra

        if resultado.orden_compra and not orden_coincide:
            # Un resultado de otra orden nunca toca esta transacción
            logger.warning('Orden de compra distinta en %s: %s', transaccion.codigo, resultado.orden_compra)
            return transaccion

        if transaccion.estado == Transaccion.Estados.REEMBOLSADA:
            return transaccion

        if transaccion.estado == Transaccion.Estados.APROBADA:
            if resultado.estado == 'reembolsada' and transaccion.reembolso_en_proceso:
                # Es el reembolso que pedimos nosotros: se confirma normalmente
                db_transaction.on_commit(
                    lambda: confirmar_reembolso(transaccion.pk, resultado.detalle or 'Reembolso confirmado por el proveedor.')
                )
                return transaccion
            if resultado.estado == 'reembolsada':
                # Reembolso o contracargo hecho fuera de NovaPay: deja de ser liquidable
                transaccion.estado = Transaccion.Estados.REEMBOLSADA
                transaccion.requiere_revision = True
                transaccion.detalle_estado = (resultado.detalle or 'Reembolso o contracargo informado por el proveedor.')[:255]
                transaccion.save(update_fields=['estado', 'requiere_revision', 'detalle_estado'])
                logger.error('Pago aprobado %s informado como reembolsado/contracargo', transaccion.codigo)
            return transaccion

        if transaccion.estado in (Transaccion.Estados.RECHAZADA, Transaccion.Estados.ANULADA):
            # Solo un pago aprobado que llega tarde reabre la transacción
            if resultado.estado != 'aprobada':
                return transaccion
            logger.warning('Pago tardío aprobado en %s (estaba %s)', transaccion.codigo, transaccion.estado)

        if resultado.estado == 'pendiente':
            return transaccion

        if resultado.estado == 'aprobada' and resultado.referencia and Transaccion.objects.filter(
            proveedor=transaccion.proveedor, referencia_proveedor=resultado.referencia[:150]
        ).exclude(pk=transaccion.pk).exists():
            # Ese pago ya se usó para otro cobro: nunca se cuenta dos veces
            logger.error('Referencia %s ya usada; no se aprueba %s', resultado.referencia, transaccion.codigo)
            return transaccion

        if resultado.estado == 'aprobada':
            if not orden_coincide:
                transaccion.requiere_revision = True
                transaccion.detalle_estado = 'El proveedor aprobó sin informar la orden de compra.'
                transaccion.save(update_fields=['requiere_revision', 'detalle_estado'])
                return transaccion

            if resultado.monto is None or resultado.monto != transaccion.monto_cobrado:
                # Nunca se aprueba un pago cuyo monto no coincide con lo cobrado
                transaccion.requiere_revision = True
                transaccion.detalle_estado = (
                    f'Monto informado ({resultado.monto}) distinto al esperado '
                    f'({transaccion.monto_cobrado}).'
                )[:255]
                transaccion.save(update_fields=['requiere_revision', 'detalle_estado'])
                logger.error('Monto distinto en %s', transaccion.codigo)
                return transaccion

            _copiar_datos(transaccion, resultado)
            transaccion.autorizado = timezone.now()

            ya_pagado_por_otra = enlace.estado == EnlacePago.Estados.PAGADO
            cancelado = enlace.estado == EnlacePago.Estados.CANCELADO

            if ya_pagado_por_otra or cancelado:
                # El dinero se cobró, pero el cobro ya no correspondía: se devuelve
                transaccion.requiere_revision = True
                transaccion.detalle_estado = (
                    'Pago duplicado: el cobro ya estaba pagado. Se reembolsa automáticamente.'
                    if ya_pagado_por_otra else
                    'El cobro fue cancelado antes del pago. Se reembolsa automáticamente.'
                )
                reembolsar_duplicado = True
            elif enlace.estado == EnlacePago.Estados.EXPIRADO:
                # El pago se inició cuando el enlace era válido: se respeta
                EnlacePago.objects.filter(pk=enlace.pk).update(estado=EnlacePago.Estados.PENDIENTE)
                enlace.estado = EnlacePago.Estados.PENDIENTE

            transaccion.estado = Transaccion.Estados.APROBADA
            transaccion.save()

            if not reembolsar_duplicado:
                db_transaction.on_commit(lambda: notificar_pago_aprobado(transaccion.pk))
        else:
            _copiar_datos(transaccion, resultado)
            transaccion.estado = {
                'rechazada': Transaccion.Estados.RECHAZADA,
                'anulada': Transaccion.Estados.ANULADA,
                'reembolsada': Transaccion.Estados.REEMBOLSADA,
            }.get(resultado.estado, Transaccion.Estados.RECHAZADA)
            transaccion.save()

    if reembolsar_duplicado:
        try:
            reembolsar(transaccion.pk, automatico=True)
        except ErrorPago:
            logger.error('No se pudo reembolsar automáticamente %s; revisar a mano.', transaccion.codigo)

    transaccion.refresh_from_db()
    return transaccion


def _copiar_datos(transaccion, resultado):
    if resultado.referencia:
        transaccion.referencia_proveedor = resultado.referencia[:150]
    if resultado.codigo_autorizacion:
        transaccion.codigo_autorizacion = resultado.codigo_autorizacion[:50]
    if resultado.ultimos_digitos:
        transaccion.ultimos_digitos = resultado.ultimos_digitos[-4:]
    if resultado.tipo_pago:
        transaccion.tipo_pago = resultado.tipo_pago[:50]
    if resultado.cuotas:
        transaccion.cuotas = resultado.cuotas
    if resultado.detalle and not transaccion.requiere_revision:
        transaccion.detalle_estado = resultado.detalle[:255]


def reembolsar(transaccion_id, usuario=None, automatico=False):
    """Devuelve el total de un pago aprobado al pagador."""
    with db_transaction.atomic():
        transaccion = Transaccion.objects.select_for_update().select_related('enlace').get(pk=transaccion_id)

        if usuario is not None and transaccion.enlace.comercio_id != usuario.pk and not usuario.is_staff:
            raise ErrorPago('No tienes permiso para reembolsar este pago.')

        if transaccion.estado != Transaccion.Estados.APROBADA:
            raise ErrorPago('Solo se pueden reembolsar pagos aprobados.')

        if transaccion.reembolso_en_proceso:
            raise ErrorPago('Ya hay un reembolso en proceso para este pago.')

        if not automatico and not transaccion.puede_reembolsarse:
            raise ErrorPago('Este pago ya fue incluido en una liquidación y no se puede reembolsar.')

        proveedor = proveedores.obtener_cualquiera(transaccion.proveedor)
        if proveedor is None:
            raise ErrorPago('El proveedor de este pago ya no está configurado.')

        # Se marca antes de llamar al proveedor: así no se liquida ni se reembolsa dos veces
        transaccion.reembolso_en_proceso = True
        transaccion.save(update_fields=['reembolso_en_proceso'])

    try:
        resultado = proveedor.reembolsar(transaccion, transaccion.monto_cobrado)
    except ErrorProveedor as exc:
        # No sabemos si el proveedor lo alcanzó a procesar: queda bloqueado para revisión manual
        Transaccion.objects.filter(pk=transaccion.pk).update(
            requiere_revision=True,
            detalle_estado='Reembolso sin respuesta del proveedor: confirmar en su panel.',
        )
        registrar_evento('reembolso_sin_respuesta', transaccion, datos={'error': str(exc)})
        raise ErrorPago('El proveedor no respondió. El reembolso quedó en revisión.') from exc

    registrar_evento(
        'reembolso' if resultado.exitoso else ('reembolso_pendiente' if resultado.pendiente else 'reembolso_rechazado'),
        transaccion,
        datos={'automatico': automatico, 'usuario': getattr(usuario, 'email', None), **resultado.datos},
    )

    if resultado.pendiente:
        Transaccion.objects.filter(pk=transaccion.pk).update(
            detalle_estado=f'Reembolso en proceso ({resultado.detalle}).'[:255]
        )
        transaccion.refresh_from_db()
        return transaccion

    if not resultado.exitoso:
        Transaccion.objects.filter(pk=transaccion.pk).update(reembolso_en_proceso=False)
        raise ErrorPago(f'El reembolso fue rechazado ({resultado.detalle}).')

    confirmar_reembolso(transaccion.pk, resultado.detalle)
    transaccion.refresh_from_db()
    return transaccion


def confirmar_reembolso(transaccion_id, detalle=''):
    """Marca como reembolsado un pago cuyo reembolso el proveedor ya confirmó."""
    with db_transaction.atomic():
        transaccion = Transaccion.objects.select_for_update().select_related('enlace').get(pk=transaccion_id)
        if transaccion.estado != Transaccion.Estados.APROBADA:
            return transaccion

        transaccion.estado = Transaccion.Estados.REEMBOLSADA
        transaccion.reembolso_en_proceso = False
        transaccion.detalle_estado = (detalle or 'Reembolso confirmado.')[:255]
        transaccion.save(update_fields=['estado', 'reembolso_en_proceso', 'detalle_estado'])

        # Si este era el pago que dejó el cobro pagado, el cobro queda anulado
        otras_aprobadas = transaccion.enlace.transacciones.filter(
            estado=Transaccion.Estados.APROBADA
        ).exclude(pk=transaccion.pk).exists()
        if transaccion.enlace.estado == EnlacePago.Estados.PAGADO and not otras_aprobadas:
            EnlacePago.objects.filter(pk=transaccion.enlace_id).update(
                estado=EnlacePago.Estados.CANCELADO
            )
    return transaccion


def conciliar_pendientes(minutos=15):
    """Consulta al proveedor los pagos que quedaron pendientes (el pagador cerró la ventana, etc.)."""
    limite = timezone.now() - timedelta(minutes=minutos)
    billeteras = proveedores.claves_billetera_propia()
    pendientes = Transaccion.objects.filter(
        estado=Transaccion.Estados.PENDIENTE,
        creado__lte=limite,
        requiere_revision=False,
    ).exclude(proveedor__in=['simulador', *billeteras])

    # Cripto a billetera propia: se revisa desde el primer minuto, y como alguien puede
    # pagar después de que venció el plazo, también los anulados de los últimos 2 días
    tardios = Transaccion.objects.filter(
        estado__in=[Transaccion.Estados.PENDIENTE, Transaccion.Estados.ANULADA],
        proveedor__in=billeteras,
        requiere_revision=False,
        creado__gte=timezone.now() - timedelta(days=3),
    )
    revisadas = 0

    for transaccion in pendientes:
        proveedor = proveedores.obtener_cualquiera(transaccion.proveedor)
        if proveedor is None:
            continue
        try:
            if transaccion.proveedor == 'webpay' and transaccion.token_proveedor:
                # Si el pagador cerró el navegador después de autorizar, falta el commit
                resultado = proveedor.confirmar(transaccion.token_proveedor)
            else:
                resultado = proveedor.consultar(transaccion)
        except ErrorProveedor:
            continue

        # Si el proveedor aún lo muestra pendiente después de 1 día, se da por abandonado
        if resultado.estado == 'pendiente' and transaccion.creado < timezone.now() - timedelta(days=1):
            resultado.estado = 'anulada'
            resultado.detalle = 'Pago abandonado por el pagador.'

        aplicar_resultado(transaccion.pk, resultado, 'conciliacion')
        revisadas += 1

    por_proveedor = {}
    for transaccion in tardios:
        por_proveedor.setdefault(transaccion.proveedor, []).append(transaccion)
    for clave, grupo in por_proveedor.items():
        revisadas += conciliar_billetera(proveedores.obtener_cualquiera(clave), grupo)
    return revisadas


def conciliar_billetera(proveedor, transacciones):
    """Revisa los cobros abiertos de una billetera propia (una sola lectura si el medio lo permite)."""
    transacciones = [t for t in transacciones if proveedor.en_ventana(t)]
    if not transacciones or not proveedor.disponible():
        return 0

    transferencias = None
    if proveedor.lectura_unica:
        desde = min(proveedor.ventana(t)[0] for t in transacciones)
        try:
            transferencias = proveedor.transferencias(desde)
        except ErrorProveedor:
            return 0

    usadas = set()
    for transaccion in transacciones:
        try:
            resultado = proveedor.consultar(transaccion, transferencias=transferencias)
        except ErrorProveedor:
            continue
        if resultado.estado == 'aprobada':
            usadas.add(resultado.referencia)
        elif transaccion.estado == Transaccion.Estados.ANULADA or resultado.estado == 'pendiente':
            continue
        aplicar_resultado(transaccion.pk, resultado, 'conciliacion')

    if transferencias is not None:
        _avisar_transferencias_sin_cobro(proveedor, transferencias, usadas)
    return len(transacciones)


def _avisar_transferencias_sin_cobro(proveedor, transferencias, usadas):
    """Deja registrada cada transferencia recibida que no calzó con ningún cobro (para revisión manual)."""
    limite = int((timezone.now() - timedelta(minutes=15)).timestamp() * 1000)
    ya_asignadas = set(
        Transaccion.objects.filter(proveedor=proveedor.clave).exclude(referencia_proveedor='')
        .values_list('referencia_proveedor', flat=True)
    )
    for t in transferencias:
        if t['txid'] in usadas or t['txid'] in ya_asignadas or t['timestamp'] > limite:
            continue
        if EventoPago.objects.filter(
            tipo=proveedor.evento_sin_cobro, proveedor=proveedor.clave, datos__txid=t['txid'],
        ).exists():
            continue
        registrar_evento(proveedor.evento_sin_cobro, proveedor=proveedor.clave, datos={
            'txid': t['txid'], 'monto': str(t['monto']), 'desde': t['desde'],
            'aviso': f'Llegó {proveedor.moneda_cobro} que no corresponde a ningún cobro: revisar a mano.',
        })
        logger.warning('%s sin cobro asociado: %s (%s)', proveedor.nombre, t['txid'], t['monto'])


def expirar_enlaces():
    return EnlacePago.objects.filter(
        estado=EnlacePago.Estados.PENDIENTE,
        expira__lte=timezone.now(),
    ).update(estado=EnlacePago.Estados.EXPIRADO)


def saldo_por_liquidar(comercio):
    """Pagos aprobados que todavía no están en ninguna liquidación vigente."""
    return Transaccion.objects.filter(
        enlace__comercio=comercio,
        estado=Transaccion.Estados.APROBADA,
        requiere_revision=False,
        reembolso_en_proceso=False,
        es_prueba=False,
        mp_vendedor_id='',  # Split de Pagos: el comercio ya recibió su dinero directo
    ).exclude(
        liquidaciones__estado__in=[Liquidacion.Estados.PENDIENTE, Liquidacion.Estados.PAGADA]
    )


def generar_liquidaciones(comercio):
    """Agrupa los pagos aprobados sin liquidar del comercio, una liquidación por moneda."""
    creadas = []
    with db_transaction.atomic():
        # Bloquear al comercio evita que dos ejecuciones liquiden los mismos pagos
        comercio.__class__.objects.select_for_update().get(pk=comercio.pk)
        transacciones = list(saldo_por_liquidar(comercio).select_for_update())
        por_moneda = {}
        for t in transacciones:
            por_moneda.setdefault(t.moneda, []).append(t)

        for moneda, grupo in por_moneda.items():
            liquidacion = Liquidacion.objects.create(
                comercio=comercio,
                moneda=moneda,
                monto=sum((t.monto_comercio for t in grupo), Decimal('0')),
                datos_abono=comercio.datos_abono(moneda),
            )
            liquidacion.transacciones.set(grupo)
            creadas.append(liquidacion)
    return creadas


def marcar_liquidacion_pagada(liquidacion_id, referencia=''):
    """Marca la liquidación como transferida y avisa al comercio. Devuelve False si ya no estaba pendiente."""
    with db_transaction.atomic():
        liquidacion = Liquidacion.objects.select_for_update().select_related('comercio').get(pk=liquidacion_id)
        if liquidacion.estado != Liquidacion.Estados.PENDIENTE:
            return False
        liquidacion.estado = Liquidacion.Estados.PAGADA
        liquidacion.pagada_en = timezone.now()
        if referencia:
            liquidacion.referencia_transferencia = referencia[:150]
        liquidacion.save(update_fields=['estado', 'pagada_en', 'referencia_transferencia'])
    db_transaction.on_commit(lambda: avisar_liquidacion_pagada(liquidacion.pk))
    return True


def avisar_liquidacion_pagada(liquidacion_id):
    try:
        liquidacion = Liquidacion.objects.select_related('comercio').get(pk=liquidacion_id)
        comercio = liquidacion.comercio
        base = getattr(settings, 'NOVAPAY_URL_BASE', '').rstrip('/')
        detalles = [
            ('Monto transferido', f'{liquidacion.monto} {liquidacion.moneda}'),
            ('Pagos incluidos', liquidacion.transacciones.count()),
        ]
        if liquidacion.referencia_transferencia:
            detalles.append(('Comprobante / referencia', liquidacion.referencia_transferencia))
        if liquidacion.datos_abono:
            detalles.append(('Cuenta de destino', liquidacion.datos_abono))
        correo.enviar(
            f'NovaPay: te transferimos {liquidacion.monto} {liquidacion.moneda}',
            f'Hola {comercio.nombre_comercio or comercio.email},\n\n'
            f'Transferimos tu liquidación por {liquidacion.monto} {liquidacion.moneda}. '
            'Según tu banco, puede tardar unas horas en verse en tu cuenta.',
            [comercio.correo_abono or comercio.email, comercio.email],
            titulo='Te transferimos tu liquidación',
            detalles=detalles,
            boton_texto='Ver mis liquidaciones',
            boton_url=f'{base}/pagos/liquidaciones/',
        )
    except Exception:
        logger.exception('No se pudo avisar la liquidación %s', liquidacion_id)


def notificar_pago_aprobado(transaccion_id):
    try:
        transaccion = Transaccion.objects.select_related('enlace__comercio').get(pk=transaccion_id)
        comercio = transaccion.enlace.comercio
        base = getattr(settings, 'NOVAPAY_URL_BASE', '').rstrip('/')
        correo.enviar(
            f'NovaPay: recibiste un pago de {transaccion.monto} {transaccion.moneda}',
            f'Hola {comercio.nombre_comercio or comercio.email},\n\n'
            f'Se aprobó el pago del cobro "{transaccion.enlace.descripcion}".',
            [comercio.email],
            titulo='¡Recibiste un pago!',
            detalles=[
                ('Monto', f'{transaccion.monto} {transaccion.moneda}'),
                ('Comisión NovaPay', f'{transaccion.comision} {transaccion.moneda}'),
                ('Para tu comercio', f'{transaccion.monto_comercio} {transaccion.moneda}'),
                ('Medio de pago', transaccion.nombre_proveedor or '—'),
                ('Orden', transaccion.orden_compra),
            ],
            boton_texto='Ver el pago',
            boton_url=f'{base}/pagos/transaccion/{transaccion.codigo}/' if base else '',
        )
    except Exception:
        logger.exception('No se pudo notificar el pago %s', transaccion_id)

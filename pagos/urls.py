from django.urls import path
from . import views

urlpatterns = [
    # Comercio
    path('crear/', views.crear_enlace, name='crear_enlace'),
    path('mis-enlaces/', views.mis_enlaces, name='mis_enlaces'),
    path('enlace/<uuid:codigo>/', views.detalle_enlace, name='detalle_enlace'),
    path('mis-transacciones/', views.mis_transacciones, name='mis_transacciones'),
    path('transaccion/<uuid:codigo>/', views.detalle_transaccion, name='detalle_transaccion'),
    path('transaccion/<uuid:codigo>/reembolsar/', views.reembolsar_transaccion, name='reembolsar_transaccion'),
    path('liquidaciones/', views.mis_liquidaciones, name='mis_liquidaciones'),
    path('conversion/', views.conversion_moneda, name='conversion_moneda'),
    path('cancelar/<uuid:codigo>/', views.cancelar_enlace, name='cancelar_enlace'),

    # Split de Pagos: conexión de la cuenta Mercado Pago del comercio
    path('mercadopago/conectar/', views.mp_conectar, name='mp_conectar'),
    path('mercadopago/conectado/', views.mp_conectado, name='mp_conectado'),
    path('mercadopago/desconectar/', views.mp_desconectar, name='mp_desconectar'),

    # Pagador (público)
    path('pagar/<uuid:codigo>/', views.detalle_pago, name='detalle_pago'),
    path('pagar/<uuid:codigo>/iniciar/', views.iniciar_pago, name='iniciar_pago'),
    path('comprobante/<uuid:codigo>/', views.comprobante, name='comprobante'),

    # Retorno del navegador desde cada proveedor
    path('retorno/webpay/', views.retorno_webpay, name='retorno_webpay'),
    path('retorno/flow/<uuid:codigo>/', views.retorno_flow, name='retorno_flow'),
    path('retorno/mercadopago/<uuid:codigo>/', views.retorno_mercadopago, name='retorno_mercadopago'),
    path('retorno/binance/<uuid:codigo>/', views.retorno_binance, name='retorno_binance'),
    path('usdt/<uuid:codigo>/', views.pago_usdt, name='pago_usdt'),

    # Avisos servidor a servidor
    path('webhook/flow/', views.webhook_flow, name='webhook_flow'),
    path('webhook/flow/reembolso/', views.webhook_flow_reembolso, name='webhook_flow_reembolso'),
    path('webhook/mercadopago/', views.webhook_mercadopago, name='webhook_mercadopago'),
    path('webhook/binance/', views.webhook_binance, name='webhook_binance'),

    # Solo desarrollo
    path('simulador/<uuid:codigo>/', views.simulador_pago, name='simulador_pago'),
]

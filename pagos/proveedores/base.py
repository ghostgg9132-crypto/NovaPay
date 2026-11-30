"""Interfaz común para todos los proveedores de pago."""
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

logger = logging.getLogger('novapay.pagos')


class ErrorProveedor(Exception):
    """El proveedor no respondió o respondió con un error."""

    def __init__(self, mensaje, status=None, datos=None, publico=False):
        super().__init__(mensaje)
        self.status = status
        self.datos = datos or {}
        # True solo si el mensaje está pensado para el cliente (sin detalles internos)
        self.publico = publico


@dataclass
class InicioPago:
    """Hacia dónde hay que mandar al pagador para que pague."""
    url: str
    token: str
    metodo_http: str = 'GET'          # 'GET' redirige, 'POST' envía un formulario
    campos: dict = field(default_factory=dict)
    datos: dict = field(default_factory=dict)


@dataclass
class ResultadoPago:
    """Estado de un pago según el proveedor (nunca según el navegador)."""
    estado: str                       # aprobada | rechazada | anulada | pendiente | reembolsada
    monto: Optional[Decimal] = None   # monto que el proveedor dice haber cobrado (CLP)
    orden_compra: str = ''
    referencia: str = ''
    codigo_autorizacion: str = ''
    ultimos_digitos: str = ''
    tipo_pago: str = ''
    cuotas: Optional[int] = None
    detalle: str = ''
    datos: dict = field(default_factory=dict)


@dataclass
class ResultadoReembolso:
    exitoso: bool
    detalle: str = ''
    datos: dict = field(default_factory=dict)
    pendiente: bool = False           # el proveedor lo procesa después (Flow)


class Proveedor:
    es_prueba = True
    moneda_cobro = 'CLP'              # en qué moneda cobra este proveedor
    clave = ''
    nombre = ''
    descripcion = ''
    metodo = 'tarjeta'

    def disponible(self):
        """True si tiene credenciales configuradas."""
        raise NotImplementedError

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        raise NotImplementedError

    def consultar(self, transaccion):
        raise NotImplementedError

    def reembolsar(self, transaccion, monto):
        raise NotImplementedError


def solicitar(metodo, url, headers=None, json_body=None, form=None, timeout=25, cuerpo_crudo=None):
    """Hace una petición HTTP y devuelve (status, datos_json)."""
    headers = dict(headers or {})
    cuerpo = None

    if cuerpo_crudo is not None:
        # Cuerpo ya serializado (necesario cuando la firma depende del texto exacto)
        cuerpo = cuerpo_crudo.encode('utf-8') if isinstance(cuerpo_crudo, str) else cuerpo_crudo
        headers.setdefault('Content-Type', 'application/json')
    elif json_body is not None:
        cuerpo = json.dumps(json_body).encode('utf-8')
        headers.setdefault('Content-Type', 'application/json')
    elif form is not None:
        cuerpo = urllib.parse.urlencode(form).encode('utf-8')
        headers.setdefault('Content-Type', 'application/x-www-form-urlencoded')

    headers.setdefault('User-Agent', 'NovaPay/1.0')
    headers.setdefault('Accept', 'application/json')

    solicitud = urllib.request.Request(url, data=cuerpo, headers=headers, method=metodo)

    try:
        with urllib.request.urlopen(solicitud, timeout=timeout) as respuesta:
            texto = respuesta.read().decode('utf-8')
            return respuesta.status, _a_json(texto)
    except urllib.error.HTTPError as exc:
        texto = exc.read().decode('utf-8', errors='replace')
        datos = _a_json(texto)
        logger.warning('Proveedor respondió %s en %s: %s', exc.code, url, texto[:500])
        raise ErrorProveedor(
            f'El proveedor respondió con error {exc.code}.',
            status=exc.code,
            datos=datos,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning('No se pudo contactar al proveedor en %s: %s', url, exc)
        raise ErrorProveedor('No se pudo contactar al proveedor de pagos.') from exc


def _a_json(texto):
    if not texto:
        return {}
    try:
        datos = json.loads(texto)
    except ValueError:
        return {'respuesta_no_json': texto[:1000]}
    return datos if isinstance(datos, (dict, list)) else {'valor': datos}


def a_decimal(valor):
    if valor is None or valor == '':
        return None
    try:
        return Decimal(str(valor))
    except Exception:
        return None

from django.db import models
from django.contrib.auth.models import AbstractUser, BaseUserManager


class UsuarioManager(BaseUserManager):

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError('El correo electrónico es obligatorio')

        email = self.normalize_email(email)
        usuario = self.model(email=email, **extra_fields)
        usuario.set_password(password)
        usuario.save(using=self._db)

        return usuario

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('rol', 'administrador')

        return self.create_user(email, password, **extra_fields)


class Usuario(AbstractUser):

    class Roles(models.TextChoices):
        ADMINISTRADOR = 'administrador', 'Administrador'
        COMERCIO = 'comercio', 'Comercio'

    class ModalidadesLiquidacion(models.TextChoices):
        CLP = 'clp', 'Pesos chilenos'
        CRIPTO = 'cripto', 'Criptomonedas'
        AMBAS = 'ambas', 'Ambas modalidades'

    class Criptomonedas(models.TextChoices):
        USDT = 'USDT', 'Tether (USDT)'
        BTC = 'BTC', 'Bitcoin (BTC)'
        ETH = 'ETH', 'Ethereum (ETH)'
        USDC = 'USDC', 'USD Coin (USDC)'

    username = None

    email = models.EmailField(
        unique=True,
        verbose_name='Correo electrónico'
    )

    rol = models.CharField(
        max_length=20,
        choices=Roles.choices,
        default=Roles.COMERCIO
    )

    nombre_comercio = models.CharField(
        max_length=150,
        blank=True
    )

    rut = models.CharField(
        max_length=12,
        blank=True
    )

    telefono = models.CharField(
        max_length=20,
        blank=True
    )

    modalidad_liquidacion = models.CharField(
        max_length=10,
        choices=ModalidadesLiquidacion.choices,
        default=ModalidadesLiquidacion.AMBAS,
        verbose_name='Modalidad de recepción'
    )

    criptomoneda_preferida = models.CharField(
        max_length=4,
        choices=Criptomonedas.choices,
        default=Criptomonedas.USDT,
        verbose_name='Criptomoneda preferida'
    )

    # Datos donde NovaPay transfiere las liquidaciones
    class Bancos(models.TextChoices):
        BANCO_CHILE = 'banco_chile', 'Banco de Chile / Edwards'
        BANCO_ESTADO = 'banco_estado', 'BancoEstado'
        SANTANDER = 'santander', 'Santander'
        BCI = 'bci', 'BCI / MACH'
        ITAU = 'itau', 'Itaú'
        SCOTIABANK = 'scotiabank', 'Scotiabank'
        BICE = 'bice', 'BICE'
        SECURITY = 'security', 'Security'
        FALABELLA = 'falabella', 'Banco Falabella'
        RIPLEY = 'ripley', 'Banco Ripley'
        CONSORCIO = 'consorcio', 'Banco Consorcio'
        INTERNACIONAL = 'internacional', 'Banco Internacional'
        COOPEUCH = 'coopeuch', 'Coopeuch'
        MERCADO_PAGO = 'mercado_pago', 'Mercado Pago'
        TENPO = 'tenpo', 'Tenpo'
        PREPAGO_LOS_HEROES = 'los_heroes', 'Prepago Los Héroes'
        OTRO = 'otro', 'Otro'

    class TiposCuenta(models.TextChoices):
        CORRIENTE = 'corriente', 'Cuenta corriente'
        VISTA = 'vista', 'Cuenta vista / CuentaRUT'
        AHORRO = 'ahorro', 'Cuenta de ahorro'

    class RedesCripto(models.TextChoices):
        TRC20 = 'TRC20', 'TRON (TRC-20)'
        ERC20 = 'ERC20', 'Ethereum (ERC-20)'
        BEP20 = 'BEP20', 'BNB Smart Chain (BEP-20)'
        BTC = 'BTC', 'Bitcoin'

    banco = models.CharField(max_length=20, choices=Bancos.choices, blank=True)
    tipo_cuenta = models.CharField(max_length=10, choices=TiposCuenta.choices, blank=True)
    numero_cuenta = models.CharField(max_length=30, blank=True)
    titular_nombre = models.CharField(max_length=150, blank=True, verbose_name='Nombre del titular')
    titular_rut = models.CharField(max_length=12, blank=True, verbose_name='RUT del titular')
    correo_abono = models.EmailField(blank=True, verbose_name='Correo para el aviso de transferencia')
    billetera_cripto = models.CharField(max_length=100, blank=True, verbose_name='Dirección de billetera')
    red_cripto = models.CharField(max_length=6, choices=RedesCripto.choices, blank=True, verbose_name='Red')

    # Un comercio nuevo no puede cobrar hasta que un administrador lo aprueba
    aprobado = models.BooleanField(
        default=False,
        verbose_name='Comercio aprobado'
    )

    aprobado_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Fecha de aprobación'
    )

    objects = UsuarioManager()

    @property
    def es_comercio(self):
        return self.rol == self.Roles.COMERCIO

    @property
    def puede_cobrar(self):
        return self.is_active and self.es_comercio and self.aprobado

    @property
    def tiene_cuenta_bancaria(self):
        return all([self.banco, self.tipo_cuenta, self.numero_cuenta, self.titular_nombre, self.titular_rut])

    @property
    def tiene_billetera(self):
        return bool(self.billetera_cripto and self.red_cripto)

    def datos_abono(self, moneda='CLP'):
        """Texto listo para copiar al transferir una liquidación."""
        lineas = []
        if moneda != 'USDT' and self.tiene_cuenta_bancaria:
            lineas += [
                f'Nombre: {self.titular_nombre}',
                f'RUT: {self.titular_rut}',
                f'Banco: {self.get_banco_display()}',
                f'Tipo de cuenta: {self.get_tipo_cuenta_display()}',
                f'Número de cuenta: {self.numero_cuenta}',
                f'Correo: {self.correo_abono or self.email}',
            ]
        elif self.tiene_billetera and (moneda == 'USDT' or not self.tiene_cuenta_bancaria):
            lineas += [
                f'Billetera ({self.get_red_cripto_display()}): {self.billetera_cripto}',
                f'Moneda preferida: {self.criptomoneda_preferida}',
            ]
        return '\n'.join(lineas)

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = []

    def __str__(self):
        return self.email


class RegistroPendiente(models.Model):
    """Registro de comercio que espera validar el código enviado por correo.

    La cuenta (Usuario) recién se crea cuando el código se valida.
    """

    email = models.EmailField(db_index=True)

    # nombre_comercio, rut, telefono y la contraseña ya cifrada (nunca en texto plano)
    datos = models.JSONField(default=dict)

    codigo_hash = models.CharField(max_length=64)

    intentos = models.PositiveSmallIntegerField(default=0)

    envios = models.PositiveSmallIntegerField(default=1)

    ultimo_envio = models.DateTimeField()

    expira = models.DateTimeField()

    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Registro pendiente de verificación'
        verbose_name_plural = 'Registros pendientes de verificación'

    def __str__(self):
        return self.email

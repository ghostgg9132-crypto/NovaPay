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

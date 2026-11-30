import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('pagos', '0008_liquidacion_datos_abono'),
    ]

    operations = [
        migrations.CreateModel(
            name='DireccionBitcoin',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('huella', models.CharField(max_length=16)),
                ('indice', models.PositiveIntegerField()),
                ('direccion', models.CharField(max_length=100, unique=True)),
                ('creado', models.DateTimeField(auto_now_add=True)),
                ('transaccion', models.OneToOneField(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name='direccion_bitcoin', to='pagos.transaccion',
                )),
            ],
            options={
                'verbose_name': 'Dirección de Bitcoin',
                'verbose_name_plural': 'Direcciones de Bitcoin',
                'constraints': [
                    models.UniqueConstraint(fields=('huella', 'indice'), name='indice_unico_por_billetera'),
                ],
            },
        ),
    ]

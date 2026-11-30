from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('geography', '0020_photos_multiples'),
    ]

    operations = [
        migrations.AddField(
            model_name='liaisonvillage',
            name='route_manuel',
            field=models.BooleanField(
                default=False,
                help_text='Un tracé validé manuellement est conservé lors des recalculs automatiques du réseau.',
                verbose_name='Itinéraire dessiné manuellement',
            ),
        ),
    ]

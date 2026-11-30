from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('geography', '0021_liaisonvillage_route_manuel'),
    ]

    operations = [
        migrations.AddField(
            model_name='liaisonvillage',
            name='trace_route_segments',
            field=models.JSONField(
                blank=True,
                default=list,
                help_text='Segments manuels typés entre villages et nœuds intermédiaires.',
                verbose_name='Segments du tracé manuel',
            ),
        ),
    ]

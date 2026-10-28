from django.db import migrations


class Migration(migrations.Migration):
    """Institutionnel est désormais un type d'abonné (0085) : la case devient inutile."""

    dependencies = [
        ('billing', '0087_pointagereleveligne'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='pointeau',
            name='estbranchementinstitutionnel',
        ),
    ]

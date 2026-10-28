from django.db import migrations, models
from django.db.models import Count

from apps.billing.types_abonne import abonne_migration


def poser_types_abonne(apps, schema_editor):
    """Institutionnel pour les branchements institutionnels, Privé (BP) / Public (BF, PMH) pour
    les autres, Particulier/Boutique normalisés pour les kiosques. La casse mixte est corrigée."""
    PointEau = apps.get_model('billing', 'PointEau')
    groupes = (
        PointEau.objects.order_by()
        .values('type_point_eau__nom_type', 'typeabonne', 'estbranchementinstitutionnel')
        .annotate(n=Count('id'))
    )
    for g in list(groupes):
        cible = abonne_migration(g['type_point_eau__nom_type'], g['typeabonne'], g['estbranchementinstitutionnel'])
        filtre = {'typeabonne': g['typeabonne'], 'estbranchementinstitutionnel': g['estbranchementinstitutionnel']}
        if g['type_point_eau__nom_type'] is None:
            filtre['type_point_eau__isnull'] = True
        else:
            filtre['type_point_eau__nom_type'] = g['type_point_eau__nom_type']
        if g['typeabonne'] is None:
            filtre.pop('typeabonne')
            filtre['typeabonne__isnull'] = True
        if cible == g['typeabonne']:
            continue
        PointEau.objects.filter(**filtre).update(typeabonne=cible)


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0084_tarifvolumetrique_institutionnel'),
    ]

    operations = [
        migrations.AlterField(
            model_name='pointeau',
            name='typeabonne',
            field=models.CharField(
                blank=True, null=True, max_length=255, verbose_name="Type d'abonné",
                choices=[('particulier', 'Particulier'), ('boutique', 'Boutique'), ('prive', 'Privé'),
                         ('public', 'Public'), ('institutionnel', 'Institutionnel')],
            ),
        ),
        migrations.RunPython(poser_types_abonne, migrations.RunPython.noop),
    ]

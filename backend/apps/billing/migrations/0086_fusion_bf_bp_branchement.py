from django.db import migrations


def fusionner_bf_bp(apps, schema_editor):
    """BF devient « Branchement » ; les points BP y sont rattachés et BP est désactivé (barèmes et
    composants d'inspection le référencent encore). Le type d'abonné (Privé / Public /
    Institutionnel), posé par 0085, remplace la distinction BF / BP."""
    TypePointEau = apps.get_model('billing', 'TypePointEau')
    PointEau = apps.get_model('billing', 'PointEau')

    bf = TypePointEau.objects.filter(nom_type='BF').first()
    bp = TypePointEau.objects.filter(nom_type='BP').first()
    cible = TypePointEau.objects.filter(nom_type='Branchement').first()

    if cible is None:
        cible = bf or bp
        if cible is None:
            return
        cible.nom_type = 'Branchement'
        cible.description = 'Branchement (ex-BF et BP)'
        cible.save(update_fields=['nom_type', 'description'])
    for ancien in (bf, bp):
        if ancien is None or ancien.pk == cible.pk:
            continue
        PointEau.objects.filter(type_point_eau_id=ancien.pk).update(type_point_eau_id=cible.pk)
        ancien.actif = False
        ancien.save(update_fields=['actif'])


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0085_types_abonne_prive_public_institutionnel'),
    ]

    operations = [
        migrations.RunPython(fusionner_bf_bp, migrations.RunPython.noop),
    ]

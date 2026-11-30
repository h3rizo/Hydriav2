from django.db import migrations, models

MODELES = ['region', 'district', 'commune', 'fokontany', 'village', 'parcelle']


def copier_photo_vers_photos(apps, schema_editor):
    for nom in MODELES:
        Modele = apps.get_model('geography', nom)
        for obj in Modele.objects.exclude(photo__isnull=True).exclude(photo='').only('id', 'photo').iterator():
            Modele.objects.filter(pk=obj.pk).update(photos=[obj.photo])


class Migration(migrations.Migration):

    dependencies = [
        ('geography', '0019_contours_admin_cle_longue'),
    ]

    operations = [
        migrations.AddField(
            model_name=nom,
            name='photos',
            field=models.JSONField(blank=True, default=list, help_text='Liste de photos (data URL base64) ; la premiere est aussi copiee dans `photo`.', verbose_name='Photos'),
        )
        for nom in MODELES
    ] + [
        migrations.RunPython(copier_photo_vers_photos, migrations.RunPython.noop),
    ]

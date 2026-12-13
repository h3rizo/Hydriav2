"""
Signals pour la gestion automatique des récupérations dans le Planning
"""
from django.db.models.signals import post_save
from django.dispatch import receiver
from .models_recuperations import Recuperation


@receiver(post_save, sender=Recuperation)
def creer_planning_recuperation_validee(sender, instance, created, **kwargs):
    """
    Inscrire automatiquement les jours (table des absences, refonte phase 7a) quand une récupération est validée par le directeur

    Règles:
    - Seulement quand statut = 'validee_directeur'
    - Une absence « recuperation » par jour (un jour déjà occupé est laissé tel quel)
    - validé = True (pas besoin de revalidation)
    - Marquer la récupération comme 'utilisee'
    """
    # Ne traiter que les récupérations validées par le directeur
    if instance.statut != 'validee_directeur':
        return

    # Vérifier qu'on n'a pas déjà créé les plannings
    if hasattr(instance, '_plannings_crees') and instance._plannings_crees:
        return

    # Vérifier qu'il y a bien des dates de début/fin
    if not instance.date_debut_recup or not instance.date_fin_recup:
        print(f"ERREUR: Récupération {instance.id} sans dates de début/fin")
        return

    from apps.planning.services_absences import inscrire_absences

    res = inscrire_absences(instance.employe, instance.date_debut_recup, instance.date_fin_recup,
                            'recuperation', est_validee=True, recuperation=instance)

    # Marquer la récupération comme utilisée
    if res.crees:
        instance.statut = 'utilisee'
        instance._plannings_crees = True  # Éviter boucle infinie
        instance.save(update_fields=['statut'])

    print(f"[OK] {res.nb_crees} jour(s) de récupération inscrit(s) pour {instance.employe.nom_complet}")

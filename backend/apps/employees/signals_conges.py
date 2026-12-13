"""
Signals pour la gestion automatique des conges dans le Planning.

Refonte du planning (phase 7a) : les jours sont écrits dans la table métier des absences
(`activites_conge`) par `apps.planning.services_absences`.
"""
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models_conges import DemandeConge


@receiver(post_save, sender=DemandeConge)
def creer_planning_conge_valide(sender, instance, created, **kwargs):
    """
    Inscrit automatiquement les jours d'un vrai conge valide.

    Ne doit pas s'executer pour les repos ou jours feries, qui ont leur
    propre workflow. Un jour deja occupe est laisse tel quel.
    """
    if instance.statut != 'validee_directeur':
        return
    if instance.type_demande not in ('conge', 'conge_demi'):
        return
    if getattr(instance, '_plannings_crees', False):
        return

    from apps.planning.services_absences import inscrire_absences

    res = inscrire_absences(instance.employe, instance.date_debut, instance.date_fin, 'conge',
                            est_validee=True, demande_conge=instance)
    instance._plannings_crees = True
    print(f"[conges] {res.nb_crees} jour(s) inscrit(s) pour {instance.employe.nom_complet}"
          f" ({len(res.deja_occupes)} deja occupe(s))")

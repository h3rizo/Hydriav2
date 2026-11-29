"""Lookup `actif` sur Employe.date_debauchage.

Un employe est actif si sa date de debauchage est vide OU pas encore passee
(date >= aujourd'hui, fuseau Madagascar). Une date future sert d'alerte RH
(contrat a regulariser) sans rendre l'employe inactif.

    Employe.objects.filter(date_debauchage__actif=True)            # actifs
    Employe.objects.filter(date_debauchage__actif=False)           # partis
    EmployeOuvrages.objects.filter(employe__date_debauchage__actif=True)

La date du jour est evaluee a l'execution de la requete (pas a l'import).

Attention : ne pas utiliser dans .exclude() ni ~Q() (Django y ajoute
"IS NOT NULL" sur les champs nullables, ce qui fausse le resultat) :
ecrire filter(date_debauchage__actif=False) a la place.
"""
from django.db.models import Lookup
from django.utils import timezone


def aujourdhui():
    """Date du jour a Madagascar (TIME_ZONE = Indian/Antananarivo)."""
    return timezone.localdate()


class DebauchageActifLookup(Lookup):
    lookup_name = 'actif'
    prepare_rhs = False

    def get_db_prep_lookup(self, value, connection):
        return ('%s', [bool(value)])

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        today = aujourdhui()
        if self.rhs:
            sql = f'({lhs} IS NULL OR {lhs} >= %s)'
        else:
            sql = f'({lhs} IS NOT NULL AND {lhs} < %s)'
        return sql, [*lhs_params, *lhs_params, today]

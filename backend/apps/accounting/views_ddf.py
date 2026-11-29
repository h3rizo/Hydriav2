"""Workflow de demande de fonds par code DIAME (remplace l'ancienne demande basée sur les budgets)."""
import re
from collections import defaultdict
from datetime import date, datetime
from urllib.parse import urlencode
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.employees.permissions import has_compta_access
from apps.organization.models import Base, ConfigDiame, Journal

from . import ddf_calcul
from .models_ddf import DemandeFondsDiame, PrevisionManuelleDiame, SoldeCompteDate

ONGLETS = ('soldes', 'manuel', 'auto', 'ddf')
# Panneau de gauche de l'onglet DDF : « soldes », « reste[:<code id>] » ou « prevu[:<code id>] »
PANNEAU_RE = re.compile(r'^(soldes|reste|prevu)(?::([0-9a-f-]{36}))?$')


def _panneau(valeur):
    m = PANNEAU_RE.match(valeur or '')
    return (m.group(1), m.group(2)) if m else (None, None)


POSTES_SIGNATAIRES = ('Responsable opérationnel', 'Assistant(e) admin',
                      'Responsable administratif et financier', 'Directeur')


def _signataires(organisations, actuel=''):
    """Surnoms des employés actifs aux postes autorisés à soumettre une DDF (+ la valeur déjà saisie)."""
    from apps.employees.models import Employe
    postes = Q()
    for nom in POSTES_SIGNATAIRES:
        postes |= Q(poste__nom_poste__iexact=nom)
    noms = {
        (e.surnom or e.nom or '').strip()
        for e in Employe.objects.filter(postes, base__organisation__in=organisations)
                                .filter(Q(date_debauchage__isnull=True) | Q(date_debauchage__gte=date.today()))
    }
    noms.discard('')
    if actuel:
        noms.add(actuel)
    return sorted(noms, key=str.lower)


ACTIONS_MODIFICATION = {'entete', 'recalculer', 'solde_ajouter', 'solde_modifier', 'solde_supprimer',
                        'prevision_ajouter', 'prevision_modifier', 'prevision_supprimer', 'ligne_commentaire'}


def _est_directeur(user, organisation_id):
    """Employé actif au poste « Directeur » de l'organisation de la demande."""
    employe = getattr(user, 'employe', None)
    if employe is None or employe.poste is None or (employe.poste.nom_poste or '').strip().lower() != 'directeur':
        return False
    if employe.date_debauchage and employe.date_debauchage < date.today():
        return False
    return getattr(employe.base, 'organisation_id', None) == organisation_id


def _avant_modification(request, demande):
    """Appelé avant toute modification du contenu d'une demande qui n'est plus en brouillon.

    Renvoie True si la modification peut se faire. Règle actuelle : refus, la demande doit être
    repassée en brouillon (par le Directeur) pour que les chiffres validés ne changent pas.
    """
    messages.error(request, f"Demande « {demande.get_statut_display()} » : repassez-la en brouillon pour la modifier.")
    return False


# action : (statuts de départ, statut d'arrivée, réservée au Directeur)
TRANSITIONS = {
    'soumettre': ({'brouillon'}, 'soumise', False),
    'valider': ({'soumise'}, 'validee', True),
    'refuser': ({'soumise'}, 'brouillon', True),
    'envoyer': ({'validee'}, 'envoyee', False),
    'rouvrir': ({'soumise', 'validee', 'envoyee'}, 'brouillon', True),
}


def _changer_statut(request, demande, action, commentaire):
    depart, arrivee, directeur_seul = TRANSITIONS[action]
    if demande.statut not in depart:
        messages.error(request, f"Action impossible : la demande est « {demande.get_statut_display()} ».")
        return
    if directeur_seul and not _est_directeur(request.user, demande.base.organisation_id):
        messages.error(request, "Seul le Directeur de l'organisation peut faire cette action.")
        return
    if action == 'refuser' and not commentaire:
        messages.error(request, "Indiquez le motif du refus.")
        return
    demande.statut = arrivee
    if action == 'valider':
        demande.valide_par, demande.valide_le = request.user, timezone.now()
    elif arrivee == 'brouillon':
        demande.valide_par = demande.valide_le = None
    if action in ('valider', 'refuser', 'rouvrir'):
        demande.commentaire_validation = commentaire
    demande.save()
    messages.success(request, f"Demande : {demande.get_statut_display()}.")


def _signataire_choisi(valeur, organisations, actuel=''):
    valeur = (valeur or '').strip()
    return valeur if valeur in _signataires(organisations, actuel) else ''


def _numero_journal(journal):
    """Valeur enregistrée comme « N° » du solde pour un journal de la base.

    Vide si le journal n'a pas de code : le solde est alors refusé (corriger la table des journaux).
    """
    return (journal.code or '').strip()[:20]


def _autorise(user):
    return user.is_superuser or has_compta_access(user)


def _bases(user):
    qs = Base.objects.exclude(volet__isnull=True).exclude(volet='').select_related('organisation')
    if user.is_superuser:
        return qs.order_by('organisation__nom_organisation', 'nom_base')
    org_id = getattr(getattr(getattr(user, 'employe', None), 'base', None), 'organisation_id', None)
    return qs.filter(organisation_id=org_id).order_by('nom_base') if org_id else qs.none()


def _mois(valeur):
    """'2026-11' ou '2026-11-01' -> date(2026, 11, 1)."""
    return datetime.strptime(valeur[:7], '%Y-%m').date().replace(day=1)


def _decimal(valeur, defaut=None):
    try:
        return Decimal(str(valeur).replace(' ', '').replace(' ', '').replace(',', '.'))
    except (InvalidOperation, TypeError):
        return defaut


def _demande(request, demande_id):
    demande = get_object_or_404(DemandeFondsDiame.objects.select_related('base__organisation'), pk=demande_id)
    if not _bases(request.user).filter(pk=demande.base_id).exists():
        return None
    return demande


@login_required
def ddf_liste(request):
    if not _autorise(request.user):
        return HttpResponseForbidden("Accès réservé à la comptabilité")
    bases = _bases(request.user)
    demandes = DemandeFondsDiame.objects.filter(base__in=bases).select_related('base')
    mois_suivant = (date.today().replace(day=1) + ddf_calcul.relativedelta(months=1))
    signataires = _signataires(bases.values('organisation'))
    moi = (getattr(getattr(request.user, 'employe', None), 'surnom', '') or '').strip()
    return render(request, 'accounting/ddf_liste.html', {
        'demandes': demandes, 'bases': bases, 'mois_defaut': mois_suivant.strftime('%Y-%m'),
        'signataires': signataires, 'soumise_defaut': moi if moi in signataires else '',
    })


@login_required
@require_POST
def ddf_creer(request):
    if not _autorise(request.user):
        return HttpResponseForbidden()
    base = _bases(request.user).filter(pk=request.POST.get('base')).first()
    try:
        mois = _mois(request.POST.get('mois_demande', ''))
    except ValueError:
        mois = None
    if base is None or mois is None:
        messages.error(request, "Choisissez une base et un mois demandé.")
        return redirect('accounting:demandes_fonds_list')
    demande, cree = DemandeFondsDiame.objects.get_or_create(base=base, mois_demande=mois, defaults={
        'taux_change': _decimal(request.POST.get('taux_change'), Decimal('5000')),
        'soumise_par': _signataire_choisi(request.POST.get('soumise_par'), [base.organisation_id]),
        'cree_par': request.user,
    })
    if not cree:
        messages.info(request, "Une demande existe déjà pour cette base et ce mois : elle est ouverte.")
    else:
        for alerte in ddf_calcul.recalculer(demande):
            messages.warning(request, alerte)
    return redirect('accounting:ddf_detail', demande_id=demande.id)


@login_required
def ddf_detail(request, demande_id):
    if not _autorise(request.user):
        return HttpResponseForbidden()
    demande = _demande(request, demande_id)
    if demande is None:
        return HttpResponseForbidden()
    onglet = request.GET.get('onglet') if request.GET.get('onglet') in ONGLETS else 'ddf'
    s = ddf_calcul.synthese(demande)
    n, mois = s['mois_en_cours'], demande.mois_demande
    codes = list(ConfigDiame.objects.order_by('code_diame'))
    codes_par_id = {str(c.id): c for c in codes}
    previsions = list(PrevisionManuelleDiame.objects.filter(base=demande.base, mois__in=[n, mois])
                      .select_related('code_diame').order_by('mois', 'code_diame__code_diame'))

    # Reste du mois en cours regroupé par code (récapitulatif de droite de l'onglet DDF)
    reste = defaultdict(lambda: ddf_calcul.ZERO)
    for p in s['reste']:
        reste[p.code_diame] += p.montant
    reste_par_code = [dict(code=c, montant=m, cle=f'reste:{c.id}')
                      for c, m in sorted(reste.items(), key=lambda kv: kv[0].code_diame)]
    reste_depenses = [row for row in reste_par_code if row['montant'] > ddf_calcul.ZERO]
    reste_recettes = [row for row in reste_par_code if row['montant'] < ddf_calcul.ZERO]
    for d in s['depenses']:
        d['cle'] = f"prevu:{d['code'].id}"
    depenses_prevues = [row for row in s['depenses'] if row['montant'] > ddf_calcul.ZERO]
    recettes_prevues = [row for row in s['depenses'] if row['montant'] < ddf_calcul.ZERO]

    # Comparaison des prévisions manuelles du mois demandé avec la DDF du mois précédent
    saisi = defaultdict(lambda: ddf_calcul.ZERO)
    for p in previsions:
        if p.mois == mois:
            saisi[p.code_diame_id] += p.montant
    ids = set(saisi) | {cid for cid in s['avant'] if codes_par_id.get(str(cid)) and codes_par_id[str(cid)].mode_prevision == 'manuel'}
    comparaison = sorted(
        (dict(code=codes_par_id[str(cid)], saisi=saisi.get(cid, ddf_calcul.ZERO), avant=s['avant'].get(cid, ddf_calcul.ZERO))
         for cid in ids if str(cid) in codes_par_id),
        key=lambda d: d['code'].code_diame)
    for c in comparaison:
        c['ecart'] = c['saisi'] - c['avant']

    # Panneau de gauche (cascade) de l'onglet DDF
    type_panneau, code_id = _panneau(request.GET.get('panneau'))
    panneau = dict(type=type_panneau, cle=request.GET.get('panneau', '') if type_panneau else '',
                   code=codes_par_id.get(code_id or ''))
    panneau['mois'] = n if type_panneau == 'reste' else mois
    if type_panneau == 'reste':
        panneau['previsions'] = [p for p in previsions if p.mois == n and (not code_id or str(p.code_diame_id) == code_id)]
    elif type_panneau == 'prevu':
        panneau['previsions'] = [p for p in previsions if p.mois == mois and (not code_id or str(p.code_diame_id) == code_id)]
        lignes = demande.lignes.select_related('code_diame').order_by('source', 'detail')
        panneau['lignes'] = lignes.filter(code_diame_id=code_id) if code_id else lignes
        panneau['avant'] = s['avant'].get(panneau['code'].id) if panneau['code'] else None

    return render(request, 'accounting/ddf_detail.html', {
        'demande': demande, 's': s, 'onglet': onglet,
        'taux': demande.taux_change or Decimal('1'),
        'soldes_tous': SoldeCompteDate.objects.filter(base=demande.base).order_by('-date', 'numero_compte')[:60],
        'journaux': Journal.objects.filter(base=demande.base).order_by('code', 'nom_journal'),
        'previsions': previsions, 'comparaison': comparaison,
        'reste_par_code': reste_par_code, 'reste_depenses': reste_depenses, 'reste_recettes': reste_recettes,
        'depenses_prevues': depenses_prevues, 'recettes_prevues': recettes_prevues, 'panneau': panneau,
        'lignes': demande.lignes.select_related('code_diame').order_by('source', 'code_diame__code_diame', 'detail'),
        'codes': codes,
        'codes_compta_n1': [c for c in codes if c.mode_prevision == 'compta_n1'],
        'mois_choix': [(n, 'Reste du mois en cours'), (mois, 'Mois demandé')],
        'date_solde_defaut': s['date_soldes'] or date.today(),
        'signataires': _signataires([demande.base.organisation_id], demande.soumise_par),
        'est_directeur': _est_directeur(request.user, demande.base.organisation_id),
    })


def _retour(demande, onglet, panneau=''):
    params = {'onglet': onglet}
    if onglet == 'ddf' and _panneau(panneau)[0]:
        params['panneau'] = panneau
    return redirect(f"{reverse('accounting:ddf_detail', args=[demande.id])}?{urlencode(params)}")


@login_required
@require_POST
def ddf_action(request, demande_id):
    """Toutes les modifications de la page (une action par formulaire)."""
    if not _autorise(request.user):
        return HttpResponseForbidden()
    demande = _demande(request, demande_id)
    if demande is None:
        return HttpResponseForbidden()
    p, action = request.POST, request.POST.get('action')

    if action in ACTIONS_MODIFICATION and demande.statut != 'brouillon' and not _avant_modification(request, demande):
        return _retour(demande, p.get('onglet') if p.get('onglet') in ONGLETS else 'ddf', p.get('panneau', ''))

    if action == 'entete':
        demande.taux_change = _decimal(p.get('taux_change'), demande.taux_change)
        demande.taux_securite = _decimal(p.get('taux_securite'), demande.taux_securite)
        demande.soumise_par = _signataire_choisi(p.get('soumise_par'), [demande.base.organisation_id], demande.soumise_par)
        demande.commentaire = p.get('commentaire', '').strip()
        demande.date_soldes = datetime.strptime(p['date_soldes'], '%Y-%m-%d').date() if p.get('date_soldes') else None
        demande.save()
        onglet = 'ddf'
    elif action == 'recalculer':
        for alerte in ddf_calcul.recalculer(demande):
            messages.warning(request, alerte)
        messages.success(request, "Prévisions automatiques recalculées.")
        onglet = 'auto'
    elif action == 'solde_ajouter':
        montant = _decimal(p.get('solde'))
        journal = Journal.objects.filter(base=demande.base, pk=p.get('journal')).first() if p.get('journal') else None
        numero = _numero_journal(journal) if journal else ''
        if not numero or not p.get('date') or montant is None:
            messages.error(request, "Journal, date et solde sont obligatoires.")
        else:
            SoldeCompteDate.objects.update_or_create(
                base=demande.base, numero_compte=numero, date=p['date'],
                defaults={'solde': montant, 'nom_compte': journal.nom_journal})
        onglet = 'soldes'
    elif action == 'solde_modifier':
        montant = _decimal(p.get('solde'))
        if montant is None:
            messages.error(request, "Solde invalide.")
        else:
            SoldeCompteDate.objects.filter(base=demande.base, pk=p.get('id')).update(solde=montant)
        onglet = 'soldes'
    elif action == 'solde_supprimer':
        SoldeCompteDate.objects.filter(base=demande.base, pk=p.get('id')).delete()
        onglet = 'soldes'
    elif action == 'prevision_ajouter':
        code = ConfigDiame.objects.filter(pk=p.get('code_diame')).first()
        montant = _decimal(p.get('montant'))
        if code is None or montant is None or not p.get('mois'):
            messages.error(request, "Mois, code DIAME et montant sont obligatoires.")
        else:
            PrevisionManuelleDiame.objects.create(base=demande.base, mois=_mois(p['mois']), code_diame=code,
                                                  libelle=p.get('libelle', '').strip(), montant=montant,
                                                  cree_par=request.user)
        onglet = 'manuel'
    elif action == 'prevision_modifier':
        montant = _decimal(p.get('montant'))
        if montant is None:
            messages.error(request, "Montant invalide.")
        else:
            PrevisionManuelleDiame.objects.filter(base=demande.base, pk=p.get('id')).update(
                montant=montant, libelle=p.get('libelle', '').strip()[:255])
        onglet = 'manuel'
    elif action == 'prevision_supprimer':
        PrevisionManuelleDiame.objects.filter(base=demande.base, pk=p.get('id')).delete()
        onglet = 'manuel'
    elif action == 'ligne_commentaire':
        demande.lignes.filter(pk=p.get('id')).update(commentaire=p.get('commentaire', '')[:500])
        onglet = 'auto'
    elif action in TRANSITIONS:
        _changer_statut(request, demande, action, p.get('commentaire_validation', '').strip())
        onglet = 'ddf'
    else:
        onglet = 'ddf'

    demande.montant_demande = ddf_calcul.synthese(demande)['fonds_necessaires']
    demande.save(update_fields=['montant_demande', 'updated_at'])
    # Les formulaires du panneau de l'onglet DDF y reviennent au lieu de basculer d'onglet.
    if p.get('onglet') in ONGLETS:
        onglet = p['onglet']
    return _retour(demande, onglet, p.get('panneau', ''))


@login_required
def ddf_export(request, demande_id):
    if not _autorise(request.user):
        return HttpResponseForbidden()
    demande = _demande(request, demande_id)
    if demande is None:
        return HttpResponseForbidden()
    from .ddf_export import construire_classeur, nom_fichier
    contenu = construire_classeur(demande)
    reponse = HttpResponse(contenu, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    reponse['Content-Disposition'] = f'attachment; filename="{nom_fichier(demande)}"'
    return reponse

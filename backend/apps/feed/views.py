from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Q, Count
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from .models import Post, Comment, Like, Dislike, PostImage
from apps.employees.models import Employe
from apps.organization.models import Ouvrage
from apps.inspections.models import Inspection
import json

import pytz

TZ_MG = pytz.timezone('Indian/Antananarivo')


# Refonte du planning : les posts d'activité pointent vers le registre des activités (même UUID que
# l'ancienne ligne plannings). Les anciens posts gardent le type de contenu planning.Planning : les deux
# sont reconnus, par nom (sans importer le modèle Planning, appelé à disparaître).
MODELES_CT_ACTIVITE = ('planning', 'activiteregistre')


def _q_ct_activite():
    return Q(content_type__app_label='planning', content_type__model__in=MODELES_CT_ACTIVITE)


def _ct_activite():
    from apps.planning.models_activites import ActiviteRegistre
    return ContentType.objects.get_for_model(ActiviteRegistre)


class _DetailsActivite(list):
    """Détails d'une activité, lisibles comme l'ancien `planning.details` dans le gabarit (all / count)."""

    def all(self):
        return self

    def count(self):
        return len(self)


def _attacher_activites(posts):
    """Résout l'objet source des posts d'activité sans lire la table plannings.

    Le gabarit lit `post.content_object.details` et `post.content_object.photo` : on lui donne la ligne
    du registre (même id), complétée par ses détails et la photo de la table métier. Un post dont
    l'activité n'existe plus n'a pas d'objet source (comme avant).
    """
    from apps.planning.models import PlanningDetail
    from apps.planning.models_activites import ActiviteRegistre
    from apps.planning.services_lecture import champs_metier

    ct_ids = set(ContentType.objects.filter(
        app_label='planning', model__in=MODELES_CT_ACTIVITE).values_list('id', flat=True))
    cibles = [p for p in posts if p.type_post == 'planning' and p.object_id and p.content_type_id in ct_ids]
    if not cibles:
        return
    ids = {p.object_id for p in cibles}
    registres = ActiviteRegistre.objects.in_bulk(list(ids))
    details = {}
    for d in (PlanningDetail.objects.filter(activite_id__in=list(registres)).select_related('designation')
              .order_by('created_at', 'id')):
        details.setdefault(d.activite_id, _DetailsActivite()).append(d)
    # Photo affichée par le gabarit (comme l'ancien objet Planning) : 50 posts au plus.
    photos = champs_metier(list(registres), ['photo'])
    for post in cibles:
        reg = registres.get(post.object_id)
        if reg is None:
            post.content_object = None
            continue
        reg.details = details.get(reg.id, _DetailsActivite())
        reg.photo = (photos.get(reg.id) or {}).get('photo')
        post.content_object = reg


def _communes_ouvrages(ouvrage_ids):
    """{ouvrage_id: (commune_id, nom_commune)} via le premier point d'eau de l'ouvrage (ou absent)."""
    from apps.billing.models import PointEau

    out = {}
    for row in (PointEau.objects.filter(ouvrage_id__in=[o for o in set(ouvrage_ids) if o])
                .order_by('ouvrage_id', 'pk')
                .values('ouvrage_id', 'parcelle__village__fokontany__commune_id',
                        'parcelle__village__fokontany__commune__nom_commune')):
        if row['ouvrage_id'] in out:
            continue
        cid = row['parcelle__village__fokontany__commune_id']
        out[row['ouvrage_id']] = (cid, row['parcelle__village__fokontany__commune__nom_commune']) if cid else None
    return {k: v for k, v in out.items() if v}


def _communes_points(point_ids):
    """{point_eau_id: nom_commune} (points sans commune absents)."""
    from apps.billing.models import PointEau

    return {
        row['id']: row['parcelle__village__fokontany__commune__nom_commune']
        for row in PointEau.objects.filter(id__in=list(set(point_ids)),
                                           parcelle__village__fokontany__commune__isnull=False)
        .values('id', 'parcelle__village__fokontany__commune__nom_commune')
    }


def _details_a_venir(nom_designation, jour_debut, jour_fin):
    """Détails d'une désignation, sur un point d'eau, dont l'activité commence entre deux jours
    (inclus, heure de Madagascar). Bornes calculées en Python."""
    from apps.planning.models import PlanningDetail
    from apps.planning.services_absences import bornes_jour

    return PlanningDetail.objects.filter(
        designation__nom=nom_designation,
        activite__date_debut__gte=bornes_jour(jour_debut)[0],
        activite__date_debut__lt=bornes_jour(jour_fin)[1],
        point_eau__isnull=False,
    ).select_related('activite__ouvrage', 'point_eau').defer('activite__ouvrage__photo', 'point_eau__photos')

# Posts « à venir » tirés des détails d'activité (paiements forfaitaires, coupures, remises en eau).
_POSTS_DETAILS = {
    'paiement_forfaitaire': {
        'titre': "💰 Paiement forfaitaire à venir - {nom}",
        'bloc': "bg-success bg-opacity-10 border-l-4 border-success p-4 rounded",
        'h4': '<h4 class="font-bold text-success mb-2">🔔 Paiement forfaitaire imminent</h4>',
        'montant': True,
        'badge': 'badge-warning',
        'alerte': 'alert alert-info mt-4',
        'icone': 'fas fa-phone-alt mr-2',
        'action': 'Action requise (Caissière):',
        'items': ("Appeler le responsable du point d'eau", "Confirmer la date de paiement",
                  "Vérifier les coordonnées bancaires si nécessaire"),
        'priorite': True,
        'tags': "paiement,forfaitaire,urgent,contact:{contact}",
    },
    'coupure_eau': {
        'titre': "🚫 Coupure d'eau programmée - {nom}",
        'bloc': "bg-error bg-opacity-10 border-l-4 border-error p-4 rounded",
        'h4': '<h4 class="font-bold text-error mb-2">⚠️ Coupure d\'eau prévue</h4>',
        'montant': False,
        'badge': 'badge-error',
        'alerte': 'alert alert-warning mt-4',
        'icone': 'fas fa-exclamation-triangle mr-2',
        'action': 'Action requise :',
        'items': ("Prévenir le responsable du point d'eau", "Confirmer la date de la coupure",
                  "Vérifier le motif de la coupure (impayés, maintenance, etc.)"),
        'priorite': True,
        'tags': "coupure,eau,urgent,contact:{contact}",
    },
    'remise_eau': {
        'titre': "✅ Remise en eau programmée - {nom}",
        'bloc': "bg-accent bg-opacity-10 border-l-4 border-accent p-4 rounded",
        'h4': '<h4 class="font-bold text-accent mb-2">💧 Remise en eau prévue</h4>',
        'montant': False,
        'badge': 'badge-accent',
        'alerte': 'alert alert-success mt-4',
        'icone': 'fas fa-check-circle mr-2',
        'action': 'Action requise :',
        'items': ("Prévenir le responsable du point d'eau", "Confirmer la date de la remise en eau",
                  "Vérifier que les conditions de remise en service sont remplies"),
        'priorite': False,
        'tags': "remise,eau,contact:{contact}",
    },
}


def _contenu_post_detail(conf, point_eau, ouvrage, commune, contact, jour, montant, jours_restants, compact):
    lignes = [
        f'<div class="{conf["bloc"]}">',
        f'    {conf["h4"]}',
        f'    <p><strong>Point d\'eau:</strong> {point_eau.nomabonne}</p>',
        f'    <p><strong>Ouvrage:</strong> {ouvrage.nom_ouvrage if ouvrage else "N/A"}</p>',
        f'    <p><strong>Commune:</strong> {commune}</p>',
        f'    <p><strong>Contact:</strong> <span class="badge badge-info">{contact}</span></p>',
        f'    <p><strong>Date prévue:</strong> {jour.strftime("%d/%m/%Y") if jour else ""}</p>',
    ]
    if conf['montant']:
        lignes.append(f'    <p><strong>Montant:</strong> {montant:,.0f} Ar</p>')
    pluriel = 's' if jours_restants > 1 else ''
    lignes += [
        f'    <p><strong>Échéance:</strong> Dans <span class="badge {conf["badge"]}">{jours_restants} jour{pluriel}</span></p>',
        '</div>',
    ]
    if not compact:
        lignes.append('')
    lignes += [
        f'<div class="{conf["alerte"]}">',
        f'    <i class="{conf["icone"]}"></i>',
        '    <div>',
        f'        <p class="font-semibold">{conf["action"]}</p>',
        '        <ul class="list-disc ml-6">',
    ]
    lignes += [f'            <li>{item}</li>' for item in conf['items']]
    lignes += ['        </ul>', '    </div>', '</div>']
    texte = '\n'.join(lignes)
    return texte if compact else f'\n{texte}\n'


def _creer_posts_details_a_venir(type_post, nom_designation, today, date_limite, compact=True):
    """Crée les posts manquants pour les détails d'une désignation dont l'activité tombe entre
    today et date_limite (inclus). Retourne le nombre de posts créés."""
    from apps.planning.models import PlanningDetail

    conf = _POSTS_DETAILS[type_post]
    details = list(_details_a_venir(nom_designation, today, date_limite))
    if not details:
        return 0
    content_type = ContentType.objects.get_for_model(PlanningDetail)
    existants = set(Post.objects.filter(
        content_type=content_type, object_id__in=[d.id for d in details], type_post=type_post,
    ).values_list('object_id', flat=True))
    communes = _communes_points([d.point_eau_id for d in details])
    crees = 0
    for detail in details:
        if detail.id in existants:
            continue
        point_eau = detail.point_eau
        activite = detail.activite
        ouvrage = activite.ouvrage if activite else None
        contact = getattr(point_eau, 'contact', None) or 'Non renseigné'
        commune = communes.get(point_eau.id) or 'Non liée'
        jour = activite.jour if activite else None
        jours_restants = (jour - today).days if jour else 0
        Post.objects.create(
            type_post=type_post,
            titre=conf['titre'].format(nom=point_eau.nomabonne),
            contenu=_contenu_post_detail(conf, point_eau, ouvrage, commune, contact, jour,
                                         detail.montant or 0, jours_restants, compact),
            auteur_employe=None, auteur_nom="Système",
            ouvrage=ouvrage,
            priorite=conf['priorite'],
            content_type=content_type,
            object_id=detail.id,
            tags=conf['tags'].format(contact=contact),
        )
        crees += 1
    return crees


def feed_home(request):
    if not request.user.is_authenticated:
        return render(request, 'feed/feed_cta.html')

    employe = Employe.objects.filter(date_debauchage__actif=True).first()
    # Exclure les posts de type planning sans ouvrage
    posts = Post.objects.select_related('auteur_employe','auteur_user','ouvrage').prefetch_related('images','commentaires__auteur_employe','commentaires__auteur_user','likes','dislikes').exclude(
        Q(type_post='planning') & Q(ouvrage__isnull=True)
    ).order_by('-date_creation')

    search = request.GET.get('search','')
    if search:
        posts = posts.filter(Q(titre__icontains=search)|Q(contenu__icontains=search))

    # Filtre par commune avec cascade simple vers ouvrages
    from apps.geography.models import Commune
    from apps.billing.models import PointEau

    commune_filter = request.GET.get('commune','')
    ouvrages_filtered = Ouvrage.objects.all().order_by('nom_ouvrage')

    if commune_filter:
        # Cascade simple: commune → ouvrage (via points d'eau)
        # Note: le champ est ouvrage_id (avec underscore) dans PointEau
        ouvrages_ids = PointEau.objects.filter(
            parcelle__village__fokontany__commune_id=commune_filter
        ).values_list('ouvrage_id', flat=True).distinct()

        # Filtrer les posts ET les ouvrages pour affichage
        posts = posts.filter(ouvrage_id__in=ouvrages_ids)
        ouvrages_filtered = ouvrages_filtered.filter(id__in=ouvrages_ids)

    ouvrage_filter = request.GET.get('ouvrage','')
    if ouvrage_filter:
        posts = posts.filter(ouvrage__nom_ouvrage__icontains=ouvrage_filter)

    employe_filter = request.GET.get('employe','')
    if employe_filter:
        posts = posts.filter(Q(auteur_employe_id=employe_filter)|Q(employe_concerne_id=employe_filter))

    type_filter = request.GET.get('type','')
    if type_filter:
        posts = posts.filter(type_post=type_filter)

    priorite_filter = request.GET.get('priorite','')
    if priorite_filter == 'true':
        posts = posts.filter(priorite=True)
    elif priorite_filter == 'false':
        posts = posts.filter(priorite=False)

    # Filtre Commune non assignée
    commune_non_assignee = request.GET.get('commune_non_assignee', '')
    if commune_non_assignee == 'true':
        posts = posts.filter(ouvrage__isnull=True)

    # Filtre Désignation (pour posts de type paiement_forfaitaire, coupure_eau, remise_eau)
    designation_filter = request.GET.get('designation', '')
    if designation_filter:
        # Récupérer les posts liés à des PlanningDetail avec cette désignation
        from apps.planning.models import PlanningDetail
        detail_ids = PlanningDetail.objects.filter(
            designation__nom__icontains=designation_filter
        ).values_list('id', flat=True)

        planningdetail_ct = ContentType.objects.get_for_model(PlanningDetail)
        posts = posts.filter(
            content_type=planningdetail_ct,
            object_id__in=detail_ids
        )

    # Filtre Statut
    statut_filter = request.GET.get('statut', '')
    if statut_filter:
        posts = posts.filter(statut=statut_filter)

    # Charger uniquement les communes liées à des ouvrages (via points d'eau)
    communes_ids = PointEau.objects.filter(
        ouvrage_id__isnull=False
    ).values_list('parcelle__village__fokontany__commune_id', flat=True).distinct()
    communes = Commune.objects.filter(id__in=communes_ids).order_by('nom_commune')

    # Ajouter les informations de like/dislike pour l'utilisateur connecté
    posts_list = list(posts[:50])
    _attacher_activites(posts_list)
    if hasattr(request.user, 'employe') and request.user.employe:
        for post in posts_list:
            post.user_liked = post.user_has_liked(request.user)
            post.user_disliked = post.user_has_disliked(request.user)
    else:
        for post in posts_list:
            post.user_liked = False
            post.user_disliked = False

    # Récupérer les désignations pour le filtre
    from apps.planning.models import Designation
    from datetime import datetime
    designations = Designation.objects.all().order_by('nom')

    # Mois en cours pour bouton "Mes plannings du mois"
    current_month = datetime.now().strftime('%Y-%m')

    context = {
        'posts': posts_list,
        'ouvrages': ouvrages_filtered,
        'employes': Employe.objects.filter(date_debauchage__actif=True).order_by('nom_employe'),
        'communes': communes,
        'designations': designations,
        'employe_actuel': employe,
        'search': search,
        'commune_filter': commune_filter,
        'ouvrage_filter': ouvrage_filter,
        'employe_filter': employe_filter,
        'type_filter': type_filter,
        'priorite_filter': priorite_filter,
        'commune_non_assignee': commune_non_assignee,
        'designation_filter': designation_filter,
        'statut_filter': statut_filter,
        'current_month': current_month,
    }
    return render(request, 'feed/feed_home.html', context)

@csrf_exempt
def post_create(request):
    if request.method == 'POST':
        # Utiliser l'utilisateur connecté au lieu d'un employé aléatoire
        auteur_nom = request.user.username if request.user.is_authenticated else 'Anonyme'
        employe = None
        if hasattr(request.user, 'employe') and request.user.employe:
            employe = request.user.employe
            # Priorité au surnom, sinon nom complet
            auteur_nom = employe.surnom or employe.nom_employe

        priorite = request.POST.get('priorite') == 'on'  # Checkbox value
        post = Post.objects.create(
            type_post='manuel',
            titre=request.POST.get('titre'),
            contenu=request.POST.get('contenu'),
            auteur_user=request.user if request.user.is_authenticated else None,
            auteur_employe=employe,
            auteur_nom=auteur_nom,
            ouvrage_id=request.POST.get('ouvrage') if request.POST.get('ouvrage') else None,
            employe_concerne_id=request.POST.get('employe_concerne') if request.POST.get('employe_concerne') else None,
            priorite=priorite
        )
        for f in request.FILES.getlist('images'):
            PostImage.objects.create(post=post,image=f)
        return JsonResponse({'success':True,'post_id':str(post.id)})
    return JsonResponse({'error':'Méthode non autorisée'},status=405)

def comment_create(request, post_id):
    print(f"[DEBUG] comment_create appelé - Method: {request.method}, Post ID: {post_id}")
    if request.method == 'POST':
        post = get_object_or_404(Post, id=post_id)
        print(f"[DEBUG] Post trouvé: {post.titre}")

        # Récupérer l'employé de l'utilisateur connecté
        if not hasattr(request.user, 'employe') or not request.user.employe:
            print(f"[DEBUG] Utilisateur non autorisé: {request.user}")
            return JsonResponse({'error': 'Utilisateur non autorisé'}, status=403)

        employe = request.user.employe
        print(f"[DEBUG] Employé: {employe.nom_employe}")
        contenu = request.POST.get('contenu')
        print(f"[DEBUG] Contenu: {contenu}")

        comment = Comment.objects.create(
            post=post,
            auteur_user=request.user if request.user.is_authenticated else None,
            auteur_employe=employe,
            # Priorité au surnom, sinon nom complet
            auteur_nom=(employe.surnom or employe.nom_employe) if employe else "Anonyme",
            contenu=contenu
        )
        print(f"[DEBUG] Commentaire créé: {comment.id}")
        return JsonResponse({
            'success': True,
            'auteur': comment.auteur_nom,
            'date': comment.date_creation.strftime('%d/%m/%Y %H:%M'),
            'contenu': comment.contenu
        })
    return JsonResponse({'error': 'Méthode non autorisée'}, status=405)

def like_toggle(request, post_id):
    print(f"[DEBUG] like_toggle appelé - Method: {request.method}, Post ID: {post_id}")
    if request.method == 'POST':
        post = get_object_or_404(Post, id=post_id)
        print(f"[DEBUG] Post trouvé: {post.titre}")

        # Récupérer l'employé de l'utilisateur connecté
        if not hasattr(request.user, 'employe') or not request.user.employe:
            print(f"[DEBUG] Utilisateur non autorisé: {request.user}")
            return JsonResponse({'error': 'Utilisateur non autorisé'}, status=403)

        employe = request.user.employe
        action_type = request.POST.get('action', 'like')  # 'like' ou 'dislike'
        print(f"[DEBUG] Action: {action_type}, Employé: {employe.nom_employe}")

        if action_type == 'like':
            # Gérer les likes
            like, created = Like.objects.get_or_create(
                post=post,
                auteur_user=request.user if request.user.is_authenticated else None,
                auteur_employe=employe
            )
            if not created:
                like.delete()
                return JsonResponse({
                    'success': True,
                    'action': 'unlike',
                    'count_likes': post.nombre_likes,
                    'count_dislikes': post.nombre_dislikes
                })
            # Si on like, retirer le dislike s'il existe
            Dislike.objects.filter(post=post, auteur_employe=employe).delete()
            return JsonResponse({
                'success': True,
                'action': 'like',
                'count_likes': post.nombre_likes,
                'count_dislikes': post.nombre_dislikes
            })
        elif action_type == 'dislike':
            # Gérer les dislikes
            dislike, created = Dislike.objects.get_or_create(
                post=post,
                auteur_user=request.user if request.user.is_authenticated else None,
                auteur_employe=employe
            )
            if not created:
                dislike.delete()
                return JsonResponse({
                    'success': True,
                    'action': 'undislike',
                    'count_likes': post.nombre_likes,
                    'count_dislikes': post.nombre_dislikes
                })
            # Si on dislike, retirer le like s'il existe
            Like.objects.filter(post=post, auteur_employe=employe).delete()
            return JsonResponse({
                'success': True,
                'action': 'dislike',
                'count_likes': post.nombre_likes,
                'count_dislikes': post.nombre_dislikes
            })

    return JsonResponse({'error': 'Méthode non autorisée'}, status=405)

def sync_feed(request):
    """Synchronise le fil d'actualité avec les activités récentes et à venir"""
    from datetime import timedelta
    from apps.inspections.models import Visite, ResultatControle
    from apps.planning.models_activites import ActiviteRegistre
    from apps.planning.services_lecture import champs_metier

    count = 0

    # 1. Synchroniser les visites récentes (7 derniers jours)
    date_limite_passe = timezone.now() - timedelta(days=7)
    visites = Visite.objects.filter(date_visite__gte=date_limite_passe).select_related('ouvrage','agent')
    visite_ct = ContentType.objects.get_for_model(Visite)
    posts_existants_visites = Post.objects.filter(content_type=visite_ct).values_list('object_id',flat=True)

    for visite in visites:
        if visite.id not in posts_existants_visites:
            # Récupérer la commune
            commune = None
            if visite.ouvrage:
                try:
                    from apps.billing.models import PointEau
                    pe = PointEau.objects.filter(ouvrage=visite.ouvrage).select_related(
                        'parcelle__village__fokontany__commune'
                    ).first()
                    if pe and pe.parcelle and pe.parcelle.village and pe.parcelle.village.fokontany:
                        commune = pe.parcelle.village.fokontany.commune
                except:
                    pass

            resultats = ResultatControle.objects.filter(visite=visite)
            total = resultats.count()
            anomalies = resultats.filter(necessite_action=True).count()

            if total > 0:
                contenu = f"Visite {visite.get_type_visite_display()} - {total} points contrôlés"
                if anomalies > 0:
                    contenu += f", {anomalies} anomalie(s) détectée(s)"
                else:
                    contenu += ", aucune anomalie"
                if visite.commentaires_generaux:
                    contenu += f"\n\n{visite.commentaires_generaux}"
            else:
                contenu = visite.commentaires_generaux or "Visite en cours"

            # Ajouter ouvrage et commune dans le contenu
            if visite.ouvrage:
                contenu += f"\n\nOuvrage : {visite.ouvrage.nom_ouvrage}"
            if commune:
                contenu += f"\nCommune : {commune.nom_commune}"

            # Tags avec commune et ouvrage
            tags = f"visite,{visite.type_visite},{visite.statut}"
            if commune:
                tags += f",commune:{commune.id}"
            if visite.ouvrage:
                tags += f",ouvrage:{visite.ouvrage.id}"

            Post.objects.create(
                type_post='inspection',
                titre=f"Visite {visite.ouvrage.nom_ouvrage if visite.ouvrage else 'terrain'}",
                contenu=contenu,
                content_type=visite_ct,
                object_id=visite.id,
                auteur_employe=visite.agent, auteur_nom=(visite.agent.surnom or visite.agent.nom_employe) if visite.agent else "Système",
                ouvrage=visite.ouvrage,
                employe_concerne=visite.agent,
                tags=tags
            )
            count += 1

    # 2. Synchroniser les activités récemment réalisées (7 derniers jours), toutes tables métier
    maintenant = timezone.now()
    activites_recentes = list(ActiviteRegistre.objects.filter(
        date_debut__gte=date_limite_passe,
        date_debut__lte=maintenant,
        ouvrage__isnull=False  # Exclure les activités sans ouvrage
    ).select_related('employe', 'type_activite', 'ouvrage').defer('ouvrage__photo').order_by('date_debut', 'id'))

    # 3. ... et les activités à venir (7 prochains jours)
    date_limite_futur = maintenant + timedelta(days=7)
    activites_a_venir = list(ActiviteRegistre.objects.filter(
        date_debut__gt=maintenant,
        date_debut__lte=date_limite_futur,
        ouvrage__isnull=False
    ).select_related('employe', 'type_activite', 'ouvrage').defer('ouvrage__photo').order_by('date_debut', 'id'))

    toutes = activites_recentes + activites_a_venir
    activite_ct = _ct_activite()
    posts_existants_activites = set(Post.objects.filter(
        _q_ct_activite(), object_id__in=[a.id for a in toutes]).values_list('object_id', flat=True))
    textes = champs_metier([a.id for a in toutes], ['bilan', 'remarque'])
    communes = _communes_ouvrages([a.ouvrage_id for a in toutes])

    def _nom_employe(emp):
        return (emp.surnom or emp.nom_employe) if emp else "Système"

    for activite in activites_recentes:
        if activite.id in posts_existants_activites or activite.ouvrage is None:
            continue
        commune = communes.get(activite.ouvrage_id)
        texte = textes.get(activite.id, {})
        type_nom = activite.type_activite.nomtype if activite.type_activite else None

        contenu = f"Activité : {type_nom or 'Non spécifiée'}"
        contenu += f"\nOuvrage : {activite.ouvrage.nom_ouvrage}"
        if commune:
            contenu += f"\nCommune : {commune[1]}"
        if texte.get('bilan'):
            contenu += f"\n\nBilan : {texte['bilan']}"
        if texte.get('remarque'):
            contenu += f"\n\nRemarque : {texte['remarque']}"

        # Tags avec commune et ouvrage
        tags = f"planning,realise,{activite.statut if activite.statut else 'termine'}"
        if commune:
            tags += f",commune:{commune[0]}"
        tags += f",ouvrage:{activite.ouvrage.id}"

        Post.objects.create(
            type_post='planning',
            titre=f"Activité réalisée - {type_nom or 'Planning'}",
            contenu=contenu,
            content_type=activite_ct,
            object_id=activite.id,
            auteur_employe=activite.employe, auteur_nom=_nom_employe(activite.employe),
            ouvrage=activite.ouvrage,
            employe_concerne=activite.employe,
            tags=tags
        )
        count += 1

    for activite in activites_a_venir:
        if activite.id in posts_existants_activites or activite.ouvrage is None:
            continue
        commune = communes.get(activite.ouvrage_id)
        texte = textes.get(activite.id, {})
        type_nom = activite.type_activite.nomtype if activite.type_activite else None

        contenu = f"Activité prévue : {type_nom or 'Non spécifiée'}"
        contenu += f"\n\nDate : {activite.date_debut.astimezone(TZ_MG).strftime('%d/%m/%Y à %H:%M')}"
        contenu += f"\nOuvrage : {activite.ouvrage.nom_ouvrage}"
        if commune:
            contenu += f"\nCommune : {commune[1]}"
        if texte.get('remarque'):
            contenu += f"\n\nRemarque : {texte['remarque']}"

        # Tags avec commune et ouvrage
        tags = f"planning,a_venir,{activite.statut if activite.statut else 'en_cours'}"
        if commune:
            tags += f",commune:{commune[0]}"
        tags += f",ouvrage:{activite.ouvrage.id}"

        # Détecter automatiquement la priorité
        titre = f"Activité à venir - {type_nom or 'Planning'}"
        priority_keywords = ['RÉPARATION', 'PAIEMENT', 'URGENT', 'PANNE', 'URGENCE', 'CRITIQUE']
        is_priority = any(keyword in titre.upper() or keyword in contenu.upper() for keyword in priority_keywords)

        Post.objects.create(
            type_post='planning',
            titre=titre,
            contenu=contenu,
            content_type=activite_ct,
            object_id=activite.id,
            auteur_employe=activite.employe, auteur_nom=_nom_employe(activite.employe),
            ouvrage=activite.ouvrage,
            employe_concerne=activite.employe,
            tags=tags,
            epingle=True,
            priorite=is_priority
        )
        count += 1

    # 4. Synchroniser les dépenses/recettes récentes (7 derniers jours)
    from apps.planning.models import PlanningDetail

    details_recents = list(PlanningDetail.objects.filter(
        created_at__gte=date_limite_passe
    ).select_related('activite__employe', 'activite__ouvrage', 'designation').defer('activite__ouvrage__photo')[:50])

    planningdetail_ct = ContentType.objects.get_for_model(PlanningDetail)
    posts_existants_details = set(Post.objects.filter(
        content_type=planningdetail_ct, object_id__in=[d.id for d in details_recents]
    ).values_list('object_id', flat=True))
    communes = _communes_ouvrages([d.activite.ouvrage_id for d in details_recents if d.activite])

    for detail in details_recents:
        activite = detail.activite
        if detail.id in posts_existants_details or activite is None or activite.employe is None:
            continue
        commune = communes.get(activite.ouvrage_id) if activite.ouvrage else None

        # Déterminer si c'est une dépense ou recette
        type_transaction = "Dépense"
        if detail.designation and hasattr(detail.designation, 'concerne_livraison'):
            if detail.designation.concerne_livraison:
                type_transaction = "Recette (Livraison)"
            elif hasattr(detail.designation, 'concerne_avance') and detail.designation.concerne_avance:
                type_transaction = "Recette (Avance)"

        contenu = f"{type_transaction} : {detail.designation.nom if detail.designation else 'N/A'}"
        contenu += f"\nQuantité : {detail.quantity}"
        contenu += f"\nMontant : {detail.montant} Ar"
        magasin = getattr(detail, 'magasin', None)
        if magasin:
            contenu += f"\nMagasin : {magasin}"
        if detail.acheteur:
            contenu += f"\nAcheteur : {detail.acheteur}"
        if activite.ouvrage:
            contenu += f"\nOuvrage : {activite.ouvrage.nom_ouvrage}"
        if commune:
            contenu += f"\nCommune : {commune[1]}"

        # Tags
        tags = f"depense,planning,{type_transaction.lower().replace(' ', '_')}"
        if commune:
            tags += f",commune:{commune[0]}"
        if activite.ouvrage:
            tags += f",ouvrage:{activite.ouvrage.id}"

        employe_nom = activite.employe.surnom if activite.employe.surnom else activite.employe.nom_employe

        Post.objects.create(
            type_post='planning',
            titre=f"{type_transaction} - {employe_nom}",
            contenu=contenu,
            content_type=planningdetail_ct,
            object_id=detail.id,
            auteur_employe=activite.employe, auteur_nom=employe_nom,
            ouvrage=activite.ouvrage,
            employe_concerne=activite.employe,
            tags=tags
        )
        count += 1

    # 5. Générer les posts pour paiements forfaitaires, coupures et remises en eau (7 prochains jours)
    today = timezone.localdate()
    date_limite_jour = today + timedelta(days=7)
    for type_post, nom_designation in (
        ('paiement_forfaitaire', 'Paiement forfaitaire'),
        ('coupure_eau', "Coupure d'eau"),
        ('remise_eau', 'Remise en eau'),
    ):
        count += _creer_posts_details_a_venir(type_post, nom_designation, today, date_limite_jour)

    return JsonResponse({'success':True,'count':count})

def sync_priority(request):
    """Synchronise automatiquement la priorité des posts basée sur des mots-clés"""
    from django.contrib import messages
    from django.shortcuts import redirect

    priority_keywords = ['RÉPARATION', 'PAIEMENT', 'URGENT', 'PANNE', 'URGENCE', 'CRITIQUE',
                         'Réparation', 'réparation', 'REPARATION', 'reparation']

    # Récupérer tous les posts
    posts = Post.objects.all()
    count_updated = 0

    for post in posts:
        titre_upper = post.titre.upper()
        contenu_upper = post.contenu.upper()

        # Vérifier si le titre ou contenu contient un mot-clé prioritaire
        is_priority = any(keyword.upper() in titre_upper or keyword.upper() in contenu_upper
                         for keyword in priority_keywords)

        # Mettre à jour uniquement si la valeur a changé
        if is_priority and not post.priorite:
            post.priorite = True
            post.save()
            count_updated += 1

    # Si requête AJAX, retourner JSON
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'success': True, 'count_updated': count_updated})

    # Sinon rediriger avec message
    messages.success(request, f'✅ {count_updated} post(s) marqué(s) comme prioritaire(s)')
    return redirect('feed:home')


@csrf_exempt
def post_change_status(request, post_id):
    """Change le statut d'un post (actif, terminé, annulé)"""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Méthode non autorisée'}, status=405)

    try:
        data = json.loads(request.body)
        statut = data.get('statut')

        if statut not in ['actif', 'termine', 'annule']:
            return JsonResponse({'success': False, 'error': 'Statut invalide'}, status=400)

        post = get_object_or_404(Post, id=post_id)
        post.statut = statut
        post.save()

        return JsonResponse({
            'success': True,
            'message': f'Post marqué comme {post.get_statut_display()}'
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@csrf_exempt
def post_delete(request, post_id):
    """Supprime un post"""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Méthode non autorisée'}, status=405)

    try:
        post = get_object_or_404(Post, id=post_id)
        post.delete()

        return JsonResponse({
            'success': True,
            'message': 'Post supprimé avec succès'
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@csrf_exempt
def post_toggle_priority(request, post_id):
    """Bascule manuellement la priorité d'un post"""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Méthode non autorisée'}, status=405)

    try:
        post = get_object_or_404(Post, id=post_id)
        post.priorite = not post.priorite
        post.save()

        return JsonResponse({
            'success': True,
            'priorite': post.priorite,
            'message': f'Post {"marqué comme prioritaire" if post.priorite else "priorité retirée"}'
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


def _generer_posts(type_post, nom_designation):
    """Posts des 7 prochains jours pour une désignation (paiement forfaitaire, coupure, remise en eau)."""
    from datetime import timedelta

    # Employé par défaut pour créer les posts
    employe_systeme = Employe.objects.filter(date_debauchage__actif=True).first()
    if not employe_systeme:
        return None
    today = timezone.localdate()
    return _creer_posts_details_a_venir(type_post, nom_designation, today, today + timedelta(days=7), compact=False)


def generer_posts_paiements_forfaitaires(request):
    """Génère automatiquement les posts pour les paiements forfaitaires à venir"""
    posts_crees = _generer_posts('paiement_forfaitaire', 'Paiement forfaitaire')
    if posts_crees is None:
        return JsonResponse({'success': False, 'error': 'Aucun employé trouvé'}, status=500)
    return JsonResponse({
        'success': True,
        'message': f'{posts_crees} post(s) de paiements forfaitaires créé(s)',
        'count': posts_crees
    })


def generer_posts_coupures_eau(request):
    """Génère automatiquement les posts pour les coupures d'eau à venir"""
    posts_crees = _generer_posts('coupure_eau', "Coupure d'eau")
    if posts_crees is None:
        return JsonResponse({'success': False, 'error': 'Aucun employé trouvé'}, status=500)
    return JsonResponse({
        'success': True,
        'message': f'{posts_crees} post(s) de coupures d\'eau créé(s)',
        'count': posts_crees
    })


def generer_posts_remises_eau(request):
    """Génère automatiquement les posts pour les remises en eau à venir"""
    posts_crees = _generer_posts('remise_eau', 'Remise en eau')
    if posts_crees is None:
        return JsonResponse({'success': False, 'error': 'Aucun employé trouvé'}, status=500)
    return JsonResponse({
        'success': True,
        'message': f'{posts_crees} post(s) de remises en eau créé(s)',
        'count': posts_crees
    })

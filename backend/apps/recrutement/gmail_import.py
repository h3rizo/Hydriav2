"""Import des candidatures recues par e-mail (Gmail, IMAP) vers `CandidatPreconfigure`.

Deux temps, pour que l'utilisateur choisisse les mails sans rien telecharger de trop :
    lister_mails()   -> en-tetes + structure seulement (rapide), avec le marqueur `deja`
    importer_mail()  -> telecharge UN mail, classe CV / lettre, cree le dossier candidat

Identifiants : RECRUTEMENT_GMAIL_USER / RECRUTEMENT_GMAIL_APP_PASSWORD dans le .env ;
a defaut, le mot de passe d'application est fourni a chaque appel (jamais enregistre).
"""
import base64
import email
import hashlib
import imaplib
import io
import os
import re
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone as dt_timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from html import unescape
from pathlib import Path
from xml.sax.saxutils import escape

import pytz
from cryptography.fernet import Fernet, InvalidToken
from decouple import config
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from .models import Candidat, CandidatPreconfigure

IMAP_HOST = 'imap.gmail.com'
EXTENSIONS_OK = ('.pdf', '.doc', '.docx')
REQUETE_DEFAUT = 'candidature OR postuler OR demande OR "relations sociales"'
EXCLURE_DEFAUT = 'google, starlink, ps-eau'
LIMITE_MAILS = 200
tz_madagascar = pytz.timezone('Indian/Antananarivo')
TEL_RE = re.compile(r'(?<!\d)(03\d[\s.]?\d{2}[\s.]?\d{3}[\s.]?\d{2})(?!\d)')
# Pieces qui accompagnent un dossier sans en etre le CV.
MOTS_AUTRES = ('diplome', 'certificat', 'attestation', 'permis', 'dossier', 'scan', 'cin', 'releve')


class GmailErreur(Exception):
    def __init__(self, message, code='erreur'):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- utilitaires

def sans_accents(texte):
    return ''.join(c for c in unicodedata.normalize('NFKD', texte or '') if not unicodedata.combining(c)).lower()


def decoder(valeur):
    if not valeur:
        return ''
    try:
        return str(make_header(decode_header(valeur)))
    except Exception:
        return str(valeur)


def separer_nom_prenom(nom_complet):
    """Convention malgache : NOM en majuscules, Prenom en casse mixte.

    Retourne (nom, prenom, certain). Sans mot en majuscules on ne peut pas savoir :
    premier mot = prenom, reste = nom, et certain=False.
    """
    mots = [m for m in re.split(r'\s+', (nom_complet or '').strip()) if m]
    if not mots:
        return '', '', False
    majuscules = [m for m in mots if len(m) > 1 and m.isupper()]
    autres = [m for m in mots if m not in majuscules]
    if majuscules and autres:
        return ' '.join(majuscules).title(), ' '.join(autres), True
    if len(mots) == 1:
        return mots[0].title(), '', False
    return ' '.join(mots[1:]).title(), mots[0].title(), False


def nom_depuis_objet(objet):
    """Mails relayes par zaraspace : 'Candidature — Charge(e) des relations sociales — Nom Prenom'."""
    morceaux = [m.strip() for m in re.split(r'\s[—–-]\s', objet or '') if m.strip()]
    return morceaux[-1] if len(morceaux) >= 3 else ''


def adresse_candidat(msg):
    """Adresse du candidat : l'expediteur, sauf mail relaye par zaraspace (candidat en copie)."""
    nom, adresse = parseaddr(decoder(msg.get('From')))
    adresse = adresse.lower()
    if not adresse or adresse.endswith('@zaraspace.com'):
        copies = [parseaddr(a)[1].lower() for a in (msg.get_all('Cc') or [])]
        copies = [c for c in copies if c and not c.endswith('@zaraspace.com')]
        return (copies[0] if copies else adresse), ''
    return adresse, nom


def corps_texte(msg):
    brut, html = '', ''
    for part in msg.walk():
        if part.get_content_disposition() == 'attachment':
            continue
        type_ = part.get_content_type()
        if type_ not in ('text/plain', 'text/html'):
            continue
        try:
            texte = part.get_payload(decode=True).decode(part.get_content_charset() or 'utf-8', errors='replace')
        except Exception:
            continue
        if type_ == 'text/plain':
            brut += texte + '\n'
        else:
            html += texte
    if brut.strip():
        return brut.strip()
    html = re.sub(r'(?is)<(script|style).*?</\1>', '', html)
    html = re.sub(r'(?i)<br\s*/?>|</p>|</div>', '\n', html)
    return unescape(re.sub(r'<[^>]+>', '', html)).strip()


def pdf_depuis_texte(titre, corps):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    tampon = io.BytesIO()
    doc = SimpleDocTemplate(tampon, pagesize=A4, leftMargin=56, rightMargin=56, topMargin=56, bottomMargin=56)
    styles = getSampleStyleSheet()
    elements = [Paragraph(escape(titre), styles['Heading3']), Spacer(1, 12)]
    for para in re.split(r'\n\s*\n', corps.strip()):
        elements.append(Paragraph(escape(para).replace('\n', '<br/>'), styles['BodyText']))
        elements.append(Spacer(1, 8))
    doc.build(elements)
    return tampon.getvalue()


# ---------------------------------------------------- classement des pieces

def role_par_nom(nom_fichier):
    """'cv', 'lettre' ou None d'apres le nom. On decoupe sur tout ce qui n'est pas lettre/chiffre :
    "CV_Jean.pdf" -> cv, jean, pdf (\\b ne marche pas, "_" etant un caractere de mot)."""
    mots = set(re.split(r'[^a-z0-9]+', sans_accents(nom_fichier)))
    est_lettre = bool(mots & {'lm', 'lettre', 'motivation'})
    est_cv = bool(mots & {'cv', 'vitae'}) or any(m.startswith('curric') for m in mots)
    if est_lettre == est_cv:
        return None
    return 'lettre' if est_lettre else 'cv'


def _texte_fichier(nom, contenu):
    ext = nom.lower().rsplit('.', 1)[-1]
    try:
        if ext == 'pdf':
            import fitz
            with fitz.open(stream=contenu, filetype='pdf') as doc:
                return sans_accents(' '.join(doc.load_page(i).get_text() for i in range(min(2, len(doc)))))[:3000]
        if ext == 'docx':
            import docx
            return sans_accents(' '.join(p.text for p in docx.Document(io.BytesIO(contenu)).paragraphs))[:3000]
    except Exception:
        pass
    return ''


def role_par_contenu(nom, contenu):
    """'cv', 'lettre', 'autre' ou None, d'apres le texte du document (le CV ne s'appelle pas toujours CV)."""
    t = _texte_fichier(nom, contenu)
    if len(t) < 40:
        return None
    lettre = sum(k in t for k in ('madame', 'monsieur', 'motivation', 'objet', 'postuler', 'agreer', 'cordialement', 'respectueuse'))
    cv = sum(k in t for k in ('curriculum', 'competence', 'experience professionnelle', 'experiences professionnelles',
                              'formation', 'langues', 'date de naissance', 'parcours', 'etat civil'))
    autre = sum(k in t[:600] for k in ('certifie', 'certificat', 'attestation', 'diplome', 'baccalaureat', 'releve de notes'))
    if autre >= 2 and autre > cv:
        return 'autre'
    if cv >= 3 and cv >= lettre:
        return 'cv'
    if lettre >= 3 and lettre > cv:
        return 'lettre'
    return None


def classer_pieces(pieces):
    """pieces : [(nom, octets)]. Retourne (cv, lettre, autres) ; cv et lettre valent None ou (nom, octets)."""
    cv = lettre = None
    inconnus = []
    for piece in pieces:
        role = role_par_nom(piece[0])
        if role == 'cv' and not cv:
            cv = piece
        elif role == 'lettre' and not lettre:
            lettre = piece
        else:
            inconnus.append(piece)
    if len(pieces) == 1 and not cv and not lettre:
        return pieces[0], None, []

    restants = []
    for piece in inconnus:
        role = role_par_contenu(*piece)
        if role == 'cv' and not cv:
            cv = piece
        elif role == 'lettre' and not lettre:
            lettre = piece
        else:
            restants.append(piece)
    if not cv and lettre:  # une lettre et un seul fichier neutre : c'est le CV
        neutres = [p for p in restants if not any(k in sans_accents(p[0]) for k in MOTS_AUTRES)]
        if len(neutres) == 1:
            cv = neutres[0]
            restants.remove(cv)
    return cv, lettre, restants


# ---------------------------------------------------------------- Gmail IMAP

def _fichier_secret():
    # Hors du dossier media/static (jamais servi) ; ignore par git.
    return Path(settings.BASE_DIR) / 'private' / 'gmail_import.enc'


def _chiffreur():
    cle = base64.urlsafe_b64encode(hashlib.sha256(('gmail-import|' + settings.SECRET_KEY).encode()).digest())
    return Fernet(cle)


def mot_de_passe_memorise():
    """Mot de passe d'application memorise via le modal ('' si aucun ou illisible)."""
    try:
        return _chiffreur().decrypt(_fichier_secret().read_bytes()).decode()
    except (OSError, InvalidToken):
        return ''


def nettoyer_secret(texte):
    """Retire tout blanc (espaces, espaces insecables, retours, caracteres invisibles) d'un mot de passe colle."""
    return re.sub(r'[\s\u200b\u200c\u200d\u2060\ufeff]+', '', texte or '')


def memoriser_mot_de_passe(mot_de_passe):
    """Chiffre et enregistre le mot de passe (a appeler apres avoir verifie qu'il fonctionne)."""
    fichier = _fichier_secret()
    fichier.parent.mkdir(parents=True, exist_ok=True)
    fichier.write_bytes(_chiffreur().encrypt(nettoyer_secret(mot_de_passe).encode()))
    try:
        os.chmod(fichier, 0o600)
    except OSError:
        pass


def oublier_mot_de_passe():
    try:
        _fichier_secret().unlink()
    except FileNotFoundError:
        pass


def identifiants(mot_de_passe=None):
    utilisateur = config('RECRUTEMENT_GMAIL_USER', default='ong.soakoja@gmail.com')
    secret = mot_de_passe or mot_de_passe_memorise() or config('RECRUTEMENT_GMAIL_APP_PASSWORD', default='') or ''
    return utilisateur, nettoyer_secret(secret)


def mot_de_passe_configure():
    return bool(mot_de_passe_memorise() or config('RECRUTEMENT_GMAIL_APP_PASSWORD', default=''))


def verifier_connexion(mot_de_passe=None):
    with connexion(mot_de_passe):
        pass


def _message_refus(detail, utilisateur):
    if 'application-specific' in detail.lower():
        return ("Gmail demande un mot de passe d'APPLICATION (16 lettres, créé sur myaccount.google.com/apppasswords), "
                "pas le mot de passe du compte.")
    return (f"Gmail a refusé ce mot de passe d'application. Vérifiez qu'il a été créé pour {utilisateur}, "
            "qu'il est complet (16 lettres) et qu'il n'a pas été supprimé.")


@contextmanager
def connexion(mot_de_passe=None):
    utilisateur, secret = identifiants(mot_de_passe)
    if not secret:
        raise GmailErreur("Mot de passe d'application Gmail requis.", code='mot_de_passe_requis')
    if not secret.isascii():
        raise GmailErreur("Le mot de passe contient des caractères inattendus : copiez uniquement les 16 lettres.",
                          code='connexion_refusee')
    imap = imaplib.IMAP4_SSL(IMAP_HOST, timeout=60)
    try:
        try:
            imap.login(utilisateur, secret)
        except imaplib.IMAP4.error as exc:
            detail = str(exc)
            auth = any(m in detail.upper() for m in ('AUTHENTICATIONFAILED', 'INVALID CREDENTIALS', 'APPLICATION-SPECIFIC'))
            if auth and not mot_de_passe:
                # Le mot de passe memorise est mort (supprime ou change cote Google) : inutile de le garder.
                oublier_mot_de_passe()
            raise GmailErreur(_message_refus(detail, utilisateur), code='connexion_refusee')
        dossier = '"[Gmail]/All Mail"'
        for ligne in imap.list()[1] or []:
            texte = ligne.decode('utf-8', errors='replace')
            if '\\All' in texte:
                dossier = texte.rsplit(' "/" ', 1)[-1].strip()
                break
        imap.select(dossier, readonly=True)
        yield imap
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def _emails_connus(adresses):
    adresses = [a for a in adresses if a]
    connus = set(CandidatPreconfigure.objects.filter(email__in=adresses).values_list('email', flat=True))
    connus |= set(Candidat.objects.filter(email__in=adresses).values_list('email', flat=True))
    return {a.lower() for a in connus}


def _ascii(texte):
    """Sans accents mais SANS changer la casse : Gmail n'accepte l'operateur OR qu'en majuscules."""
    return ''.join(c for c in unicodedata.normalize('NFKD', texte or '') if not unicodedata.combining(c))


def construire_recherche(depuis, requete=None, exclure=(), avec_pj=False):
    """Requete Gmail (X-GM-RAW). requete=None -> mots-cles par defaut ; '' -> tous les mails.

    exclure : fragments d'expediteur a ignorer (ex. google, starlink, ps-eau)."""
    morceaux = [f'after:{depuis:%Y/%m/%d}', '-in:sent']
    if avec_pj:
        morceaux.append('has:attachment (filename:pdf OR filename:doc OR filename:docx)')
    for fragment in exclure:
        fragment = re.sub(r'[^A-Za-z0-9@._-]', '', _ascii(str(fragment)))
        if fragment:
            morceaux.append(f'-from:"{fragment}"')
    requete = REQUETE_DEFAUT if requete is None else _ascii(requete).strip()
    if requete:
        morceaux.append(f'({requete})')
    # Les guillemets internes doivent rester \" dans l'argument IMAP entre guillemets.
    return ' '.join(morceaux).replace('\\', '').replace('"', '\\"')


def lister_mails(depuis, requete=None, mot_de_passe=None, exclure=(), avec_pj=False):
    """Mails recus depuis `depuis` (date) correspondant a la requete, du plus recent au plus ancien."""
    recherche = construire_recherche(depuis, requete, exclure, avec_pj)
    with connexion(mot_de_passe) as imap:
        statut, data = imap.uid('SEARCH', 'X-GM-RAW', f'"{recherche}"')
        if statut != 'OK':
            raise GmailErreur('Recherche Gmail impossible.')
        uids = (data[0].split() if data and data[0] else [])[-LIMITE_MAILS:]

        brut = []
        for i in range(0, len(uids), 40):
            statut, reponse = imap.uid('FETCH', b','.join(uids[i:i + 40]),
                                       '(UID BODYSTRUCTURE BODY.PEEK[HEADER.FIELDS (FROM CC SUBJECT DATE)])')
            courant = None
            for item in reponse or []:
                if isinstance(item, tuple):
                    courant = {'meta': item[0].decode('latin-1'), 'entetes': item[1]}
                    brut.append(courant)
                elif isinstance(item, bytes) and courant is not None:
                    courant['meta'] += item.decode('latin-1')

    mails = []
    for element in brut:
        m_uid = re.search(r'UID (\d+)', element['meta'])
        if not m_uid:
            continue
        msg = email.message_from_bytes(element['entetes'])
        adresse, nom_exp = adresse_candidat(msg)
        objet = decoder(msg.get('Subject'))
        try:
            date_mail = parsedate_to_datetime(msg.get('Date')).astimezone(tz_madagascar)
        except Exception:
            date_mail = None
        pieces = []
        for nom in re.findall(r'"(?:FILENAME|NAME)"\s+"([^"]*)"', element['meta'], flags=re.I):
            nom = decoder(nom)
            if nom.lower().endswith(EXTENSIONS_OK) and nom not in pieces:
                pieces.append(nom)
        mails.append({
            'uid': m_uid.group(1),
            'date': date_mail.isoformat() if date_mail else '',
            'date_affichee': date_mail.strftime('%d/%m/%Y %H:%M') if date_mail else '',
            'email': adresse,
            'nom': nom_exp or nom_depuis_objet(objet),
            'objet': objet,
            'pieces': pieces,
            'nb_pieces': max(len(pieces), len(re.findall(r'"ATTACHMENT"', element['meta'], flags=re.I))),
        })

    connus = _emails_connus([m['email'] for m in mails])
    existants = {p.email.lower(): p for p in CandidatPreconfigure.objects.filter(
        email__in=[m['email'] for m in mails])}
    for m in mails:
        m['deja'] = m['email'] in connus
        m['repostule'] = False
        existant = existants.get(m['email'])
        if m['deja'] and existant and m['date']:
            try:
                if datetime.fromisoformat(m['date']) > existant.date_candidature:
                    m['deja'], m['repostule'] = False, True
            except (TypeError, ValueError):
                pass
    mails.sort(key=lambda m: m['date'], reverse=True)
    return mails


def _piece_jointe(msg, nom_voulu):
    for part in msg.walk():
        nom = decoder(part.get_filename())
        if nom and nom == nom_voulu:
            return nom, part.get_payload(decode=True), part.get_content_type()
    return None


def piece_mail(uid, nom, mot_de_passe=None):
    """Une piece jointe d'un mail, pour l'ouvrir avant de decider (nom, octets, type MIME)."""
    if not nom.lower().endswith(EXTENSIONS_OK):  # jamais de .html & co servis depuis notre domaine
        raise GmailErreur('Seuls les fichiers PDF et Word peuvent etre ouverts.')
    with connexion(mot_de_passe) as imap:
        statut, reponse = imap.uid('FETCH', str(uid), '(BODY.PEEK[])')
    if statut != 'OK' or not reponse or not isinstance(reponse[0], tuple):
        raise GmailErreur(f'Mail {uid} introuvable.')
    piece = _piece_jointe(email.message_from_bytes(reponse[0][1]), nom)
    if not piece or not piece[1]:
        raise GmailErreur(f'Piece jointe introuvable : {nom}')
    return piece


def importer_mail(uid, poste, mot_de_passe=None, roles=None, extraire=True):
    """Importe UN mail. Retourne un dict {statut: ok|deja|sans_cv, ...} ; avec `preconfig` si cree.

    `roles` : choix manuel {nom_de_fichier: 'cv' | 'lettre' | 'ignorer'} ; les pieces non citees
    restent classees automatiquement.
    `extraire` : lit le CV et la lettre avec Claude pour remplir naissance, domicile, formation,
    experiences et pretention (les textes sont envoyes a l'API Anthropic)."""
    with connexion(mot_de_passe) as imap:
        statut, reponse = imap.uid('FETCH', str(uid), '(BODY.PEEK[])')
    if statut != 'OK' or not reponse or not isinstance(reponse[0], tuple):
        raise GmailErreur(f'Mail {uid} introuvable.')
    msg = email.message_from_bytes(reponse[0][1])

    adresse, nom_exp = adresse_candidat(msg)
    objet = decoder(msg.get('Subject'))
    if not adresse:
        raise GmailErreur("Adresse e-mail du candidat introuvable.")
    try:
        date_mail = parsedate_to_datetime(msg.get('Date'))
    except Exception:
        date_mail = None
    if date_mail and timezone.is_naive(date_mail):
        date_mail = timezone.make_aware(date_mail, dt_timezone.utc)
    repost = None
    if adresse in _emails_connus([adresse]):
        existant = CandidatPreconfigure.objects.filter(email__iexact=adresse).select_related('poste').first()
        if existant and existant.poste_id != poste.id:
            return {'statut': 'deja', 'email': adresse,
                    'message': f'Deja importe pour le poste {existant.poste.nom_poste}.'}
        if not existant or not date_mail or date_mail <= existant.date_candidature:
            return {'statut': 'deja', 'email': adresse, 'message': 'Deja importe (e-mail existant).'}
        repost = existant  # nouveau mail d'un candidat connu pour ce poste : il a repostule

    pieces = []
    for part in msg.walk():
        nom = decoder(part.get_filename())
        if nom and nom.lower().endswith(EXTENSIONS_OK):
            contenu = part.get_payload(decode=True)
            if contenu:
                pieces.append((nom, contenu))
    forces = {n: r for n, r in (roles or {}).items() if r in ('cv', 'lettre', 'ignorer')}
    if forces:
        cv = next((p for p in pieces if forces.get(p[0]) == 'cv'), None)
        lettre = next((p for p in pieces if forces.get(p[0]) == 'lettre'), None)
        restantes = [p for p in pieces if p[0] not in forces]
        cv_auto, lettre_auto, autres = classer_pieces(restantes) if restantes else (None, None, [])
        cv, lettre = cv or cv_auto, lettre or lettre_auto
    else:
        cv, lettre, autres = classer_pieces(pieces)
    if not cv:
        return {'statut': 'sans_cv', 'email': adresse,
                'message': f'Aucun CV reconnu ({len(pieces)} piece(s) jointe(s) PDF/Word).'}

    corps = corps_texte(msg)
    nom, prenom, certain = separer_nom_prenom(nom_exp or nom_depuis_objet(objet) or adresse.split('@')[0])
    lettre_source = 'fichier'
    if not lettre:
        if corps:
            lettre = (f'lettre_motivation_{re.sub(r"[^a-z0-9]+", "_", sans_accents(nom or prenom))}.pdf',
                      pdf_depuis_texte(f'Lettre de motivation - {prenom} {nom}'.strip(), corps))
            lettre_source = 'mail'
        else:
            lettre_source = 'aucune'

    telephone = TEL_RE.search(corps)
    if repost:
        with transaction.atomic():
            repost.cv.save(cv[0], ContentFile(cv[1]), save=False)
            if lettre:
                repost.lettre_motivation.save(lettre[0], ContentFile(lettre[1]), save=False)
            repost.date_derniere_candidature = date_mail
            repost.commentaire_analyse = ((repost.commentaire_analyse or '') +
                f"\n[A repostulé le {timezone.localtime(date_mail):%d/%m/%Y}] Nouveau mail : {objet}").strip()
            repost.save()
        return {'statut': 'repostule', 'email': adresse, 'nom': f'{prenom} {nom}'.strip(), 'cv': cv[0],
                'lettre': lettre_source, 'nom_incertain': not certain}

    commentaire = f"Importé depuis Gmail. Objet : {objet}"
    if telephone:
        commentaire += f"\nTél. : {telephone.group(1)}"
    if not certain:
        commentaire += "\n(Nom / prénom à vérifier : séparation automatique incertaine.)"

    # Lecture du CV et de la lettre par Claude (hors transaction : appel reseau). Jamais bloquant.
    champs, extraction = {}, 'desactivee'
    if extraire:
        from . import extraction_cv
        lettre_texte = texte_lettre(lettre, lettre_source, corps, extraction_cv)
        champs, message = extraction_cv.extraire_profil(cv, lettre_texte, poste.nom_poste)
        extraction = 'ok' if champs else 'indisponible'
        if champs:
            commentaire += ("\nNaissance, domicile, formation, expériences et prétention remplis "
                            "automatiquement depuis le CV et la lettre : à vérifier.")
        else:
            commentaire += f"\n(Champs non remplis automatiquement : {message}.)"

    with transaction.atomic():
        preconfig = CandidatPreconfigure(
            email=adresse, poste=poste, nom=nom[:100], prenom=prenom[:100],
            screening_statut='a_analyser', commentaire_analyse=commentaire, **champs)
        preconfig.cv.save(cv[0], ContentFile(cv[1]), save=False)
        if lettre:
            preconfig.lettre_motivation.save(lettre[0], ContentFile(lettre[1]), save=False)
        preconfig.save()
        if date_mail:
            # auto_now_add ignore toute valeur passee a la creation : on corrige apres coup.
            CandidatPreconfigure.objects.filter(pk=preconfig.pk).update(date_creation=date_mail)

    return {'statut': 'ok', 'email': adresse, 'nom': f'{prenom} {nom}'.strip(), 'cv': cv[0],
            'lettre': lettre_source, 'nom_incertain': not certain, 'preconfig': preconfig,
            'cv_octets': cv[1], 'autres_pieces': [a[0] for a in autres],
            'extraction': extraction, 'champs_remplis': len(champs)}


def texte_lettre(lettre, lettre_source, corps, extraction_cv):
    """Texte de la lettre : le fichier si l'utilisateur en a envoye un, sinon le corps du mail."""
    if lettre and lettre_source == 'fichier':
        texte = extraction_cv.texte_document(lettre[0], lettre[1], extraction_cv.LIMITE_TEXTE_LETTRE)
        if texte:
            return texte
    return corps or ''

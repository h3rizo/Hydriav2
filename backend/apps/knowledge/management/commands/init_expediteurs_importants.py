"""Crée (sans doublon) la liste initiale des personnes importantes de la Mémoire et rapproche leurs employés.

    python manage.py init_expediteurs_importants                # crée / complète la liste
    python manage.py init_expediteurs_importants --appliquer    # + marque leurs mails non évalués
    python manage.py init_expediteurs_importants --dry-run      # n'écrit rien

Une personne déjà présente garde son niveau et son employé ; une importance déjà posée sur un mail n'est
jamais modifiée.
"""
from django.core.management.base import BaseCommand

from apps.knowledge.importance import apply_to_existing, match_employe
from apps.knowledge.models import ExpediteurImportant, KnowledgeItem

INITIAL_SENDERS = (
    'natasha.aymon@interaide.org',
    'damien.duportal@interaide.org',
    'david.frey@interaide.org',
    'matthias.camus@interaide.org',
    'margot.clarys@interaide.org',
    'belahadyrhomersylvio@gmail.com',
    'jeanchristiantsira19@gmail.com',
    'lydiekaihuen@gmail.com',
)


class Command(BaseCommand):
    help = "Crée la liste initiale des expéditeurs importants (niveau 5) et rapproche les employés."

    def add_arguments(self, parser):
        parser.add_argument('--appliquer', action='store_true', help="Marque aussi les mails existants non évalués.")
        parser.add_argument('--dry-run', action='store_true', help="Ne rien écrire.")

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        for email in INITIAL_SENDERS:
            last_name = (KnowledgeItem.objects.filter(sender_email__iexact=email).exclude(sender_name='')
                         .order_by('-source_date').values_list('sender_name', flat=True).first() or '')
            employe = match_employe(email, last_name)
            sender = ExpediteurImportant.objects.filter(email=email).first()
            state = 'existe déjà' if sender else 'à créer'
            if not dry_run:
                if not sender:
                    sender = ExpediteurImportant(email=email, label=last_name, importance=5)
                if not sender.employe_id and employe:
                    sender.employe = employe
                sender.save()
            who = f'employé {employe.surnom or employe.nom} ({employe.nom})' if employe else 'AUCUN employé rapproché'
            self.stdout.write(f'[INFO] {email} : {state}, {who}')
        if dry_run:
            for email in INITIAL_SENDERS:
                count = KnowledgeItem.objects.filter(kind=KnowledgeItem.EMAIL, importance__isnull=True,
                                                     sender_email__iexact=email).count()
                self.stdout.write(f'[INFO] {email} : {count} mail(s) non évalué(s) à marquer')
        elif options['appliquer']:
            for email, count in apply_to_existing().items():
                self.stdout.write(f'[INFO] {email} : {count} mail(s) marqué(s)')

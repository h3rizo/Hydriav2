# Mémoire Hydria — connexion Gmail OAuth

## Fonctionnement

Le module Mémoire Hydria utilise OAuth 2.0 avec le scope Google `gmail.readonly`. Il ne peut donc ni envoyer, ni modifier, ni supprimer des messages Gmail.

Après connexion, le bouton **Synchroniser Gmail** récupère les nouveaux messages depuis la dernière synchronisation. Chaque message est identifié par son `gmail_message_id` et son `Message-ID`, ce qui évite les doublons lors des synchronisations répétées.

Les jetons d’accès et de rafraîchissement sont chiffrés en base avec une clé dérivée de `SECRET_KEY`. Les mails déjà archivés restent conservés si le compte Gmail est déconnecté.

## Configuration Google Cloud

1. Ouvrir Google Cloud Console.
2. Créer ou sélectionner un projet.
3. Activer **Gmail API**.
4. Configurer l’écran de consentement OAuth.
5. Créer un identifiant OAuth de type **Application Web**.
6. Ajouter l’URI de redirection exact :

```text
https://www.hydria.mg/memoire/gmail/oauth/callback/
```

Pour le développement local :

```text
http://localhost:8000/memoire/gmail/oauth/callback/
```

## Variables d’environnement

```dotenv
GMAIL_OAUTH_CLIENT_ID=xxx.apps.googleusercontent.com
GMAIL_OAUTH_CLIENT_SECRET=xxx
GMAIL_OAUTH_REDIRECT_URI=https://www.hydria.mg/memoire/gmail/oauth/callback/
GMAIL_OAUTH_SCOPES=https://www.googleapis.com/auth/gmail.readonly
```

Ne jamais placer le secret client dans GitHub ou dans un template. En production, renseigner ces variables dans l’environnement du service Gunicorn, puis redémarrer le service.

## Migration

```bash
python manage.py migrate knowledge
```

## Test

1. Ouvrir `/memoire/` avec un utilisateur connecté.
2. Cliquer sur **Connecter Gmail**.
3. Autoriser l’accès en lecture seule.
4. Cliquer sur **Synchroniser Gmail**.
5. Vérifier que les mails apparaissent dans la recherche.
6. Relancer une synchronisation : les mêmes mails ne doivent pas être dupliqués.

## Dépannage

- `OAuth Gmail doit encore être configuré` : une variable `GMAIL_OAUTH_*` manque.
- `redirect_uri_mismatch` : l’URI de Google Cloud doit être strictement identique à `GMAIL_OAUTH_REDIRECT_URI`.
- `invalid_grant` : déconnecter puis reconnecter Gmail pour obtenir un nouveau consentement.
- Les mails existants sont conservés même après déconnexion.

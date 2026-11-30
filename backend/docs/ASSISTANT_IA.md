# Assistant IA du chatbot Hydria

Page : `/assistant/` (app `backend/chatbot/`). Endpoint inchangé : `POST /assistant/api/send-message/`.

## Principe

L'assistant répond aux questions des employés dans cet ordre :

1. **Une page Hydria répond déjà** : il donne le chiffre, calculé par la *même fonction* que la page, et le lien vers la page déjà filtrée.
2. **Aucune page ne répond** : il calcule avec ses outils, puis avec le SQL de secours s'il est activé.
3. **Évolution ou comparaison** : il affiche un graphique (Chart.js, `metadata.chart_data`).

Si le LLM est désactivé ou indisponible, l'ancien assistant à mots-clés (`services/ai_assistant.py`) répond, comme avant.
L'assistant est réservé aux employés et aux administrateurs. Les clients (`ClientUser`) gardent l'ancien assistant.

## Fichiers

| Fichier | Rôle |
|---|---|
| `chatbot/services/llm_client.py` | Clients Gemini (HTTP via `requests`) et Claude (SDK `anthropic`), boucle d'appel d'outils |
| `chatbot/services/hydria_bot.py` | Instructions du modèle, orchestration, repli sur l'ancien assistant |
| `chatbot/services/bot_tools.py` | Outils : `chercher_lieu`, `chercher_ouvrage`, `chercher_page`, `stats_reseau`, `recettes`, `evolution_recettes`, `lien_page`, `graphique`, `requete_sql` (optionnel) |
| `chatbot/services/page_catalog.py` | Catalogue des pages connues et construction des liens filtrés (validés, jamais écrits par le modèle) |
| `chatbot/tests_bot.py` | Tests sans base ni réseau |
| `apps/accounting/views_dashboard_recettes.py` | Nouvelle fonction `calculer_synthese_recettes()`, partagée par la page et le bot |
| `templates/dashboard/main.html` | Les filtres de l'URL (`?region_id=…&commune_id=…&annee=…`) priment sur ceux mémorisés |
| `templates/chatbot/chat_interface.html` | Nettoyage HTML (DOMPurify) des réponses générées |

## Configuration (`.env` / `.env.production`)

```ini
HYDRIA_BOT_PROVIDER=gemini
GEMINI_API_KEY=xxxxxxxx            # https://aistudio.google.com -> "Get API key"
GEMINI_MODEL=gemini-flash-latest   # vérifier le nom des modèles gratuits dans AI Studio
```

Pour passer plus tard à Claude : `HYDRIA_BOT_PROVIDER=anthropic`, puis `ANTHROPIC_API_KEY` (déjà lue par `settings.py`) et éventuellement `HYDRIA_BOT_ANTHROPIC_MODEL`.
Pour couper l'assistant IA : `HYDRIA_BOT_PROVIDER=none`.

### Palier gratuit Gemini : confidentialité

Sur le palier gratuit, Google réutilise les questions et les réponses pour améliorer ses produits. C'est pourquoi :
- les outils ne renvoient que des **agrégats** (comptages, sommes, taux) et des noms de lieux ou d'ouvrages ;
- aucun nom, téléphone ou numéro d'abonné n'est envoyé ;
- le SQL libre est **désactivé** par défaut.

Ne pas activer le SQL libre sur des tables d'abonnés tant que le palier gratuit est utilisé.

Quand le quota gratuit est atteint (HTTP 429), l'utilisateur voit un message « quota atteint, réessayez dans quelques minutes ».

## Tests

```powershell
cd backend
python manage.py test chatbot.tests_bot --testrunner django.test.runner.DiscoverRunner
```

Test manuel après déploiement :
- « Combien d'habitants à Mahambo ? » → chiffre + lien vers le tableau de bord filtré sur la commune
- « Population desservie dans le district de Fenoarivo Atsinanana en 2025 ? »
- « Taux de recouvrement 2026 de la commune de … ? » → lien vers la Synthèse Recettes Eau filtrée
- « Graphique de l'évolution des recettes de la région Analanjirofo depuis 2025 »

## Déploiement VPS

1. Envoyer les fichiers listés ci-dessus. `settings.py` diverge sur le serveur : **ajouter** le bloc « Assistant IA du chatbot », ne pas écraser le fichier.
2. Ajouter les variables dans le `.env` du serveur.
3. Recharger gunicorn par `kill -HUP` (jamais `kill` simple ; les templates sont mis en cache).
4. Aucune migration, aucune nouvelle dépendance (`requests` et `anthropic` sont déjà installés).

## Ajouter une page au catalogue

1. Vérifier que la page lit ses filtres dans l'URL (`request.GET` côté Django, ou `location.search` en JavaScript).
2. Ajouter une entrée dans `PAGES` (`page_catalog.py`) : `id`, `titre`, `url_name`, `description`, `sujets`, `filtres` (nom → `uuid` / `annee` / `texte`), `chaine_geo` si la page se filtre par lieu.
3. Si la page affiche des chiffres, extraire son calcul dans une fonction réutilisable, puis ajouter un outil dans `bot_tools.py` qui l'appelle (voir `outil_recettes`).
4. Ajouter un test dans `tests_bot.py`.

## SQL de secours (optionnel)

```ini
HYDRIA_BOT_SQL_ENABLED=True
HYDRIA_BOT_SQL_TABLES=geography_region,geography_district,geography_commune,geography_fokontany,geography_village
```

Les garde-fous sont dans `verifier_sql()` : une seule requête `SELECT`, aucun mot-clé d'écriture, tables listées uniquement, `LIMIT` imposé, transaction `READ ONLY` et `statement_timeout`.
Pour plus de sûreté, créer ensuite un rôle PostgreSQL dédié en lecture seule (`GRANT SELECT` sur ces seules tables).

## Limites connues / suite

- `evolution_recettes` est annuelle. Une évolution mensuelle demande d'exposer le détail par mois de `_compute_volume_summary` / `_compute_forfaitaire_summary`.
- La synthèse des recettes ne se filtre pas par fokontany ni par village (la page non plus).
- Le chat flottant (s'il appelle un autre endpoint) n'est pas encore branché.

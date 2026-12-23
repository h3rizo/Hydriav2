# Hydria Compta : plan

Demande du 2026-12-22 : toutes les pages et tous les circuits de la compta dans une appli bureau, sans l'agent DiameX (Python) ni
`RANGER_SCANS_DIAMEX.bat`. Chantier mené en parallèle du site Rust et des autres applis bureau.

## Décisions
1. **Les pages viennent de compta.hydria.mg.** Une soixantaine d'écrans (environ 61 000 lignes de gabarits) qui changent plusieurs fois par
   jour : les recopier serait long et toujours en retard. La fenêtre de l'appli les ouvre directement. Quand le site Rust les aura repris,
   il suffira de changer d'adresse.
2. **Le moteur DiameX est dans l'appli** (`moteur/`). Il répond sur `127.0.0.1:8765` comme l'agent : les pages ne changent pas, et Chrome
   en profite aussi tant que l'appli est ouverte.
3. **Aucun jeton ni fichier de configuration.** L'envoi au serveur se fait avec la session de l'utilisateur connecté dans la fenêtre.
   Le serveur n'accepte l'import des écritures que sur `www.hydria.mg` et les scans que sur `compta.hydria.mg` : le moteur envoie
   chaque demande au bon endroit, avec la même session.
4. **Écrans natifs** pour ce qui n'existe pas sur le site ou doit marcher sans Internet : rangement des scans, état du moteur, puis
   consultation d'Access et saisie hors ligne.
5. Espace Cargo séparé de `rust_bureau/` : deux sessions peuvent travailler sans se gêner. Même verrou de versions et même
   `CARGO_TARGET_DIR=C:\hb-target`.

## Garde-fous
- Montants figés si la ligne est pointée (Match) ou validée (1.RP, 2.RAF) ; contrôle refait sur Access.
- Écritures refusées si la requête ne vient pas d'une page hydria.mg. L'agent ne le vérifiait que pour les rapprochements et l'historique.
- Ouverture de fichiers limitée aux documents (PDF, images, Office) : jamais de programme.
- Les pages du site n'ont accès à aucune commande de l'appli, seulement au moteur local. La fenêtre n'ouvre que hydria.mg et la
  connexion Google ; les autres liens partent dans le navigateur.
- L'autorisation « réseau local » de Chromium est désactivée dans la fenêtre (`LocalNetworkAccessChecks`) : sans cela, chaque poste
  devrait l'accepter. Le moteur contrôle l'origine de chaque écriture.
- La fenêtre prévient avant de se fermer si un import, un export ou un rangement est en cours.
- Rangement des scans : sauvegarde de la base, tout ou rien, jamais d'écrasement, refus si la base ou le mois semble mauvais.
- Essais uniquement sur des copies de bases.

## Lots
- [x] **C1 Moteur** : lecture, import, export des temporaires, modification, pointage, soldes réels, tiers, scans, compta avant 2025.
- [x] **C2 Appli** : fenêtre, menu, moteur intégré, rangement des scans, état du moteur, installateur. 0.1.0 installée le 2026-12-23 ;
  import réel de Fénérive avec le compte de l'utilisateur : 7 522 lignes, mêmes totaux dans Access et sur le serveur. Envoi des scans
  et rangement pas encore faits avec un vrai compte.
- [ ] **C3 Confort** : plusieurs fenêtres côte à côte (« Nouvelle fenêtre » existe déjà), port 8765 réservé même si l'ancien agent est lancé après l'appli, glisser-déposer des scans, lien avec Hydria Scan, mise à jour automatique.
- [ ] **C4 Hors ligne** : consultation des écritures lues dans Access, puis saisie en file d'attente (socle `bureau-core`).
- [ ] **C5 Autres postes** : contrôle du pilote Access 64 bits, installation, retrait de l'agent Python.

L'inventaire des pages est dans [INVENTAIRE.md](INVENTAIRE.md).

## Essais (`outils/`)
Toujours sur une copie de base, avec un faux serveur sur le PC. Aucun n'écrit dans une vraie base ni sur le site.
| Script | Ce qu'il vérifie |
|---|---|
| `comparer_agent.py` | mêmes demandes à l'agent Python et au moteur : réponses, envois, contenu final des bases et des classeurs |
| `essai_rangement.py` | rangement complet, liens comparés à une base de référence, refus si un scan différent est déjà en place |
| `essai_appli.py` | la fenêtre pilotée de bout en bout : session, menu, onglets, téléchargement, outils |
| `essai_site.py` | le vrai site, sans connexion : la page HTTPS joint le moteur |

Écarts voulus avec l'agent : Rec suivant toujours entier (l'agent donnait 150,01 après 149,01), dates écrites en vraies dates, refus si la
table Tiers manque, erreur claire si la ligne n'existe plus, page PDF à la taille réelle du papier, messages avec accents.

## Construire l'installateur
```powershell
$env:CARGO_TARGET_DIR = 'C:\hb-target'; cd app\src-tauri; cargo tauri build --bundles nsis
```
En développement seulement : `HYDRIA_COMPTA_SERVEUR` et `HYDRIA_COMPTA_PORT` remplacent le site et le port du moteur.

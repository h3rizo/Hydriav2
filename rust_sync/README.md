# Hydria Sync (Rust)

Réécriture en Rust du client de synchronisation PC (`android_app/HydriaAppAndroid/syncclient`, Kotlin + Java embarqué).
Même serveur (`backend/apps/sync`), mêmes fichiers : `%APPDATA%\HydriaSync\config.json`, `preferences.json`, `sync.log`, et
`<dossier>\.hydria-sync\state.json` ; la version Rust reprend l'état de la version Kotlin sans rien retélécharger.

## Organisation

- `crates/hydria-sync-core` : moteur (portage fidèle de `SyncEngine.kt`), arborescence, API (`Serveur` + client `reqwest`/`rustls`),
  protection NTFS (API Windows), stockage sûr. Tests : `cargo test` (49 tests, faux serveur en mémoire ; les tests de protection
  créent leurs dossiers dans le profil).
- `app/` : application Tauri 2 (fenêtre HTML sans étape de construction, icône animée dans la zone de notification).

## Différences avec la version Kotlin

- **État écrit de façon sûre** : `state.json.tmp` vidé sur le disque, ancienne version gardée en `state.json.bak`, jamais
  d'écriture directe sur le seul exemplaire. Un état illisible est mis de côté (`state.json.illisible-<date>`) et repris de la copie
  de secours ; sans secours, l'état est reconstruit (fichiers identiques reconnus, rien n'est envoyé pendant cette synchronisation).
  Cause de la panne du 2026-11-16 (« Failed to launch JVM ») : `state.json` de 1,5 Mo coupé par un arrêt brutal.
- Fichier déjà présent et identique à celui du serveur : adopté, pas retéléchargé. Téléchargements en flux (pas en mémoire).
- Interface : pause (1 h, 4 h, jusqu'au lendemain), prochaine synchronisation, activité avec icônes (clic = afficher dans
  l'Explorateur), conflits avec « Comparer / Prendre celle du serveur / Garder ma version » (confirmation Windows), onglet Réglages,
  espace disque, fichiers suivis, message réseau lisible.
- Confirmations par `MessageBoxW` (Annuler par défaut) : `confirm()` ne s'affiche pas dans Tauri et les boutons personnalisés du
  plugin de dialogue renvoient le premier libellé quel que soit le bouton.

## Construire

```powershell
$env:CARGO_TARGET_DIR = "C:\hs-target"   # chemin court : le dépôt dépasse vite MAX_PATH
cd rust_sync\app\src-tauri
cargo tauri build                          # bundle\nsis\Hydria Sync_<v>_x64-setup.exe et bundle\msi\...
```

Icônes : `cargo test -p hydria-sync ecrire_icones -- --ignored` puis `cargo tauri icon icons/source.png -o icons`.
Essai sans toucher au vrai compte : `HYDRIA_SYNC_DIR=<dossier vide>` (le démarrage avec Windows est alors désactivé).

## Installer à la place de la version Kotlin

1. Quitter l'ancienne Hydria Sync (zone de notification > Quitter) puis la désinstaller (Paramètres > Applications). Les deux versions
   partagent `instance.lock` : tant que l'ancienne tourne, la nouvelle se contente de lui demander d'afficher sa fenêtre.
2. Installer `Hydria Sync_2.0.0_x64-setup.exe` (par utilisateur, sans droits administrateur). L'entrée de démarrage `HydriaSync`
   est réécrite vers la nouvelle application.
3. `hydria-sync.exe --lever-protection` rend le dossier libre (appelé automatiquement par le désinstalleur).

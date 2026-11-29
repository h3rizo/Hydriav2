; Crochets de l'installeur NSIS (Tauri).
; Avant la desinstallation : rend le dossier synchronise libre (les dossiers verrouilles par la protection ne pourraient plus
; etre supprimes), puis retire l'entree de demarrage automatique (meme nom que la version Kotlin).
!macro NSIS_HOOK_PREUNINSTALL
  ExecWait '"$INSTDIR\hydria-sync.exe" --lever-protection'
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "HydriaSync"
!macroend

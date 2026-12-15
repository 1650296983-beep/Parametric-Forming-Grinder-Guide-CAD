; v1.0.0/v1.0.1 updater exits before their sidecar shutdown handler runs.
; New clients stop the engine gracefully before installation; this installer
; hook is the bridge fallback that prevents a legacy sidecar from locking files.
; A fresh installation can target an existing directory. Identify our previous
; engine and its bundled template before touching any files or processes.
!macro NSIS_HOOK_PREINSTALL
  !define _FGCAD_SIDECAR_CLEANUP_DONE "fgcad_sidecar_cleanup_done_${__LINE__}"
  StrCmp $INSTDIR "" ${_FGCAD_SIDECAR_CLEANUP_DONE}
  IfFileExists "$INSTDIR\sidecar\forming_grinder_cad_sidecar.exe" 0 ${_FGCAD_SIDECAR_CLEANUP_DONE}
  IfFileExists "$INSTDIR\sidecar\_internal\templates\triple_single_down_up\config.yaml" 0 ${_FGCAD_SIDECAR_CLEANUP_DONE}
  nsExec::ExecToStack '"$SYSDIR\taskkill.exe" /F /T /IM forming_grinder_cad_sidecar.exe'
  Pop $0
  Pop $1
  Sleep 500
  ; Only PyInstaller's runtime tree can contain obsolete Python packages.
  RMDir /r "$INSTDIR\sidecar\_internal"
  IfFileExists "$INSTDIR\sidecar\_internal\*.*" 0 ${_FGCAD_SIDECAR_CLEANUP_DONE}
  Sleep 500
  RMDir /r "$INSTDIR\sidecar\_internal"
  ${_FGCAD_SIDECAR_CLEANUP_DONE}:
  !undef _FGCAD_SIDECAR_CLEANUP_DONE
!macroend

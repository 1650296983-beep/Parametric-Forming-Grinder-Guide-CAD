; v1.0.0/v1.0.1 updater exits before their sidecar shutdown handler runs.
; New clients stop the engine gracefully before installation; this installer
; hook is the bridge fallback that prevents a legacy sidecar from locking files.
; It also clears the previous PyInstaller onedir sidecar tree before extraction
; so removed packages (such as legacy _internal\websockets or _internal\httptools
; from pre-v1.3.2 builds) never linger as empty namespace packages across upgrades.
!macro NSIS_HOOK_PREINSTALL
  nsExec::ExecToStack '"$SYSDIR\taskkill.exe" /F /T /IM forming_grinder_cad_sidecar.exe'
  Pop $0
  Pop $1
  Sleep 500
  !define _FGCAD_SIDECAR_CLEANUP_DONE "fgcad_sidecar_cleanup_done_${__LINE__}"
  StrCmp $INSTDIR "" ${_FGCAD_SIDECAR_CLEANUP_DONE}
  RMDir /r "$INSTDIR\sidecar"
  IfFileExists "$INSTDIR\sidecar\*.*" 0 ${_FGCAD_SIDECAR_CLEANUP_DONE}
  Sleep 500
  RMDir /r "$INSTDIR\sidecar"
  ${_FGCAD_SIDECAR_CLEANUP_DONE}:
  !undef _FGCAD_SIDECAR_CLEANUP_DONE
!macroend

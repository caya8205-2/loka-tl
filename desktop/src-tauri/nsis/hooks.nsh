!macro NSIS_HOOK_PREINSTALL
  nsExec::ExecToStack '"$SYSDIR\taskkill.exe" /F /T /IM loka-backend.exe'
  Pop $0
  Pop $1
  Sleep 500
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  nsExec::ExecToStack '"$SYSDIR\taskkill.exe" /F /T /IM loka-backend.exe'
  Pop $0
  Pop $1
  Sleep 500
!macroend

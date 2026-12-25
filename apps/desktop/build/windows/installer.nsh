; What the installer for Windows does in addition to the script of electron-builder.
; https://www.electron.build/nsis#custom-nsis-script

!include "LogicLib.nsh"

; Exit codes for a silent install (`/S`):
;   0    done
;   5    the app is open and could not be closed (ERROR_ACCESS_DENIED)
;   112  not enough space on the disk (ERROR_DISK_FULL)

; The disk needs room for the package, for the unpacked files, and for the installed files.
; In MB, because a big disk has more KB than a number holds here.
!macro customInit
  !ifdef APP_64_UNPACKED_SIZE
    IntOp $R2 ${APP_64_UNPACKED_SIZE} / 1024
    IntOp $R2 $R2 * 5
    IntOp $R2 $R2 / 2
    ${GetRoot} "$INSTDIR" $R0
    ${DriveSpace} "$R0\" "/D=F /S=M" $R1
    ${if} $R1 < $R2
      MessageBox MB_OK|MB_ICONSTOP "${PRODUCT_NAME} needs $R2 MB of free space on drive $R0 while it installs. There are $R1 MB.$\r$\n$\r$\nFree some space and start the installer again. Nothing was changed." /SD IDOK
      SetErrorLevel 112
      Quit
    ${endif}
  !endif
!macroend

; Windows lets nobody write to a program while it runs. This needs neither PowerShell nor
; `tasklist`, which some companies block. Sets RESULT to 1 or 0.
!macro nxIsRunning RESULT
  StrCpy ${RESULT} 0
  ${if} ${FileExists} "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
    ClearErrors
    FileOpen $R9 "$INSTDIR\${APP_EXECUTABLE_FILENAME}" a
    ${if} ${Errors}
      StrCpy ${RESULT} 1
    ${else}
      FileClose $R9
    ${endif}
    ClearErrors
  ${endif}
!macroend

; Asks before it closes a running app, then lets the app stop by itself, so that the engine
; finishes its writes. Only an app that hangs is stopped by force.
!macro customCheckAppRunning
  !insertmacro nxIsRunning $R0
  ${if} $R0 == 1
    ${ifNot} ${isUpdated}
      MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION "$(appRunning)" /SD IDOK IDOK +3
      SetErrorLevel 5
      Quit
    ${endif}
    DetailPrint "$(appClosing)"
    ${do}
      ExecWait '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" --quit'
      StrCpy $R1 0
      ${do}
        !insertmacro nxIsRunning $R0
        ${if} $R0 == 0
        ${orIf} $R1 >= 35 ; The app gives the engine 30 seconds.
          ${break}
        ${endif}
        Sleep 1000
        IntOp $R1 $R1 + 1
      ${loop}
      ${if} $R0 == 1
        nsExec::Exec '"$SYSDIR\taskkill.exe" /F /T /IM "${APP_EXECUTABLE_FILENAME}"'
        Pop $R1
        Sleep 1000
        !insertmacro nxIsRunning $R0
      ${endif}
      ${if} $R0 == 0
        ${break}
      ${endif}
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(appCannotBeClosed)" /SD IDCANCEL IDRETRY +3
      SetErrorLevel 5
      Quit
    ${loop}
  ${endif}
!macroend

; Runs only when the user removes the app, and not during an update.
!macro customUnInstall
  ${ifNot} ${isUpdated}
    ${GetParameters} $R0
    ClearErrors
    ${GetOptions} $R0 "/S" $R1
    ${if} ${Errors}
      MessageBox MB_OK|MB_ICONINFORMATION "${PRODUCT_NAME} is removed now. Your workspaces stay on this computer, in:$\r$\n$\r$\n$LOCALAPPDATA\${PRODUCT_NAME}$\r$\n$\r$\nDelete this folder yourself when you no longer need them."
    ${endif}
  ${endif}
!macroend

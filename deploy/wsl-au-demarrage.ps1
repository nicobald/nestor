# Etape 1 : lancer WSL (Ubuntu) au demarrage de Windows et le garder allume.
# A executer UNE fois dans PowerShell ouvert "en tant qu'administrateur" :
#   powershell -ExecutionPolicy Bypass -File deploy\wsl-au-demarrage.ps1
#
# Mode S4U : la tache tourne sous ton compte, que tu sois connecte ou non
# (apres une mise a jour, WSL repart sans ouvrir de session), et SANS
# enregistrer de mot de passe. Limite : pas d'acces aux partages reseau Windows.
# `sleep infinity` ne fait rien, mais tant qu'il tourne, WSL reste allume ; et au
# demarrage de WSL, systemd lance Docker, Ollama et le service orchestr.

$ErrorActionPreference = "Stop"   # s'arreter a la premiere erreur

$nom       = "WSL-toujours-allume"
$action    = New-ScheduledTaskAction -Execute "C:\Windows\System32\wsl.exe" -Argument "-d Ubuntu --exec sleep infinity"
$trigger   = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
             -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
             -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $nom -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "OK : tache '$nom' creee. Test sans redemarrer : Start-ScheduledTask -TaskName '$nom'"

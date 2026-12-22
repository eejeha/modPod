param([switch]$Install, [switch]$Rollback)
$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskName 'modPod-Voortgang' -TaskPath '\'
$actions = @($task.Actions)
$old = $actions[0]
if ($old.Arguments -notmatch 'modpod-voortgang\.py"' -or $actions.Count -gt 2) { throw 'Onverwachte bestaande taak' }
if ($actions.Count -eq 2 -and $actions[1].Arguments -notmatch 'modpod-publish\.py"') { throw 'Andere tweede actie aanwezig' }
if ($Rollback) {
    if ($actions.Count -eq 2) { Set-ScheduledTask -TaskName $task.TaskName -TaskPath $task.TaskPath -Action $old | Out-Null }
    Write-Output 'Alleen de oorspronkelijke actie is actief.'
    return
}
if ($old.Arguments -notmatch '--ffprobe\s+"([^"]+)"') { throw 'ffprobe-pad ontbreekt' }
$probe = $Matches[1]
$python = (& py -3.12 -c 'import sys; print(sys.executable)')
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $python)) { throw 'Python 3.12 ontbreekt' }
$scriptPath = Join-Path $PSScriptRoot 'modpod-publish.py'
if ($task.State -eq 'Running') { throw 'Wacht tot modPod-Voortgang klaar is' }
& $python -X utf8 $scriptPath --ffprobe $probe
if ($LASTEXITCODE -ne 0) { throw 'Proefrun mislukt. Taak ongewijzigd.' }
if (!$Install) { return }
$backup = Join-Path $PSScriptRoot ('modPod-Voortgang-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.xml')
Export-ScheduledTask -TaskName $task.TaskName -TaskPath $task.TaskPath | Set-Content -LiteralPath $backup -Encoding Unicode
$next = New-ScheduledTaskAction -Execute $python -Argument ('-X utf8 "' + $scriptPath + '" --ffprobe "' + $probe + '" --publish') -WorkingDirectory $PSScriptRoot
Set-ScheduledTask -TaskName $task.TaskName -TaskPath $task.TaskPath -Action @($old,$next) | Out-Null
Write-Output "Taak bijgewerkt. Back-up $backup"
Start-ScheduledTask -TaskName $task.TaskName -TaskPath $task.TaskPath
Write-Output 'Taak gestart. Controleer D:\Music\Data\MatchV2\Scheduled\latest.log'

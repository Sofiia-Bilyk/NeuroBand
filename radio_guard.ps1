# Runs in the interactive user's session. Closing the parent's pipe also restores the radio.
param([switch]$Ask)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime]
[void][Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime]
[void][Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime]
function Resolve-RadioTask($Operation,[Type]$ResultType) {
  $method=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1' } | Select-Object -First 1
  $task=$method.MakeGenericMethod($ResultType).Invoke($null,@($Operation))
  if(-not $task.Wait(6000)){throw 'Radio request timed out'}
  $task.Result
}
function Get-IntelRadio {
  $radios=@(Resolve-RadioTask ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]) | Where-Object { $_.Kind -eq 'Bluetooth' })
  if($radios.Count -ne 1){throw 'Expected one Bluetooth radio'}
  $radios[0]
}
function Set-IntelRadioState($state) {
 $radio=Get-IntelRadio
 if($radio.State -eq $state){return}
 $access=Resolve-RadioTask ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
 if($access -ne 'Allowed'){throw "Bluetooth toggle access: $access"}
 $result=Resolve-RadioTask ($radio.SetStateAsync([Windows.Devices.Radios.RadioState]$state)) ([Windows.Devices.Radios.RadioAccessStatus])
 if($result -ne 'Allowed'){throw "Bluetooth toggle result: $result"}
 for($i=0;$i -lt 30;$i++){
   Start-Sleep -Milliseconds 300
   if((Get-IntelRadio).State -eq $state){return}
 }
 throw 'Radio did not change state'
}

$lock=[Threading.Mutex]::new($false,'Local\BaseLineIntelRadio')
try { $owned=$lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned=$true }
if(-not $owned){[Console]::WriteLine('The radio is already in use by Neural Band Lab.');exit 1}
$restoreRadio=$false
$restoreFind=$false
$exitCode=0
try {
    if ($Ask) {
        $notice='Allow BaseLine to use the Intel Bluetooth radio? This temporarily disconnects Bluetooth accessories and closes the Samsung Find client if running. Use the built-in keyboard and trackpad. Windows Bluetooth and Samsung Find will be restored on exit.'
        # Topmost and system modal: the caller is a hidden helper, so the prompt must not open behind the browser.
        $answer=(New-Object -ComObject WScript.Shell).Popup($notice,60,'BaseLine - Neural Band', 0x104 + 0x20 + 0x1000 + 0x40000)
        if ($answer -ne 6){throw 'Bluetooth access was not approved.'}
    }
    $original=(Get-IntelRadio).State
    if($original -notin @('Off','On')){throw 'Check the Bluetooth switch in Windows.'}
    # No changes if the caller already canceled.
    [Console]::WriteLine('CONFIRMED')
    if([Console]::ReadLine() -ne 'prepare'){throw 'Canceled.'}
    $restoreRadio=$original -eq 'On'
    if($restoreRadio){Set-IntelRadioState Off}
    # Wait for Windows audio endpoints to release the USB device.
    $limit=[DateTime]::UtcNow.AddSeconds(14)
    do {
        $busy=Get-CimInstance Win32_SystemDriver -Filter "Name='BthHFEnum' OR Name='BthA2dp'" |
            Where-Object State -ne 'Stopped'
        if(-not $busy){break}
        Start-Sleep -Milliseconds 400
    } while([DateTime]::UtcNow -lt $limit)
    if($busy){throw 'Bluetooth audio is busy. End calls and disconnect headsets, then retry.'}
    Start-Sleep -Seconds 5
    $client=Get-Process -Name SamsungFindClient -ErrorAction SilentlyContinue | Where-Object {
        $_.SessionId -eq (Get-Process -Id $PID).SessionId -and
        $_.Path -like 'C:\Program Files\WindowsApps\SAMSUNGELECTRONICSCO.LTD.SamsungFind_*\SamsungFindClient.exe'
    }
    if ($client) {
        $restoreFind=$true
        $client | Stop-Process -ErrorAction Stop
        Start-Sleep -Milliseconds 500
    }
    [Console]::WriteLine('READY')
    # EOF on normal release, cancellation or parent termination.
    $null=[Console]::ReadLine()
} catch {
    [Console]::WriteLine($_.Exception.Message)
    $exitCode=1
} finally {
    if ($restoreRadio) {
        Start-Sleep -Seconds 2
        $restored=$false
        for($attempt=0;$attempt -lt 4;$attempt++){
            try { Set-IntelRadioState On; $restored=$true; break }
            catch { Start-Sleep -Seconds 2 }
        }
        if(-not $restored){$exitCode=2}
    }
    if($restoreFind -and -not (Get-Process -Name SamsungFindClient -ErrorAction SilentlyContinue)){
        try {
            Start-Process -FilePath "$env:WINDIR\explorer.exe" -ArgumentList 'shell:AppsFolder\SAMSUNGELECTRONICSCO.LTD.SamsungFind_3c1yjt4zspk6g!App' -WindowStyle Hidden
        } catch { $exitCode=3 }
    }
    $lock.ReleaseMutex()
    $lock.Dispose()
}
exit $exitCode

# READ-ONLY server check for the CRM. It changes nothing, installs nothing and prints no password or key.
# On the server: open PowerShell (normal, not Administrator is fine), paste this whole file, press Enter,
# then copy the result between the two "=====" lines back to the chat.
$ErrorActionPreference = "SilentlyContinue"
function Line($name, $value) { "{0,-34} {1}" -f $name, $value }
"===== CRM SERVER CHECK START ====="

$os = Get-CimInstance Win32_OperatingSystem
Line "Windows" "$($os.Caption) (build $($os.BuildNumber), $($os.OSArchitecture))"
Line "Up since (last restart)" $os.LastBootUpTime
Line "Time zone" (Get-TimeZone).Id

$cpu = Get-CimInstance Win32_Processor
Line "CPU" (($cpu | Select-Object -First 1).Name.Trim())
Line "CPU cores (physical / logical)" "$(($cpu | Measure-Object NumberOfCores -Sum).Sum) / $(($cpu | Measure-Object NumberOfLogicalProcessors -Sum).Sum)   (need 4 or more)"
Line "RAM (GB)" ("{0:N1}   (need 8 or more)" -f ($os.TotalVisibleMemorySize / 1MB))
Line "RAM free now (GB)" ("{0:N1}" -f ($os.FreePhysicalMemory / 1MB))

"--- disks (need 100 GB or more free, SSD) ---"
Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | ForEach-Object {
    Line "Drive $($_.DeviceID)" ("{0:N0} GB total, {1:N0} GB free" -f ($_.Size / 1GB), ($_.FreeSpace / 1GB))
}
Get-PhysicalDisk | ForEach-Object { Line "Physical disk $($_.DeviceId)" "$($_.MediaType), $([math]::Round($_.Size / 1GB)) GB, $($_.BusType)" }

"--- stays on ---"
Line "Power plan" ((powercfg /getactivescheme) -replace '.*\((.*)\).*', '$1')
$sleepAC = (powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE | Select-String "Current AC Power Setting Index") -replace '.*: ', ''
Line "Sleep after (AC, seconds; 0 = never)" ([Convert]::ToInt32($sleepAC.Trim(), 16))
Line "Windows Update service" (Get-Service wuauserv).Status
Line "Time sync service" (Get-Service w32time).Status

"--- software already there ---"
foreach ($tool in "python", "py", "git", "nssm", "caddy", "pg_dump", "psql") {
    $c = Get-Command $tool -ErrorAction SilentlyContinue
    Line $tool $(if ($c) { $c.Source } else { "not installed" })
}
if (Get-Command python -ErrorAction SilentlyContinue) { Line "python version" (python --version 2>&1) }
if (Get-Command git -ErrorAction SilentlyContinue) { Line "git version" (git --version) }

"--- network ---"
Line "Remote Desktop port" (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp").PortNumber
Get-NetFirewallProfile | ForEach-Object { Line "Firewall $($_.Name)" $(if ($_.Enabled) { "on" } else { "OFF" }) }
$listen = Get-NetTCPConnection -State Listen | Where-Object { $_.LocalAddress -notin "127.0.0.1", "::1" } | Select-Object -ExpandProperty LocalPort -Unique | Sort-Object
Line "Ports open to the network" ($listen -join ", ")
Line "Folder C:\crm exists" (Test-Path C:\crm)
"===== CRM SERVER CHECK END ====="

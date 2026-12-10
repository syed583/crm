# Close every incoming port on the server except: Remote Desktop (42020) from the office IP only, and the website ports 80 and 443
# for everyone (Caddy: 80 only sends people to https and renews the certificate; 443 is the CRM over https).
# Outgoing traffic stays allowed (needed for GitHub, Python packages, MT5, Sumsub, email, Windows Update).
#
# HOW TO USE (on the server, PowerShell "Run as Administrator"):
#   1. Preview, changes nothing:     .\firewall-lockdown.ps1
#   2. Only after the Owner says yes: .\firewall-lockdown.ps1 -Apply
# If anything goes wrong, open the server through the provider's VNC console and run:
#   netsh advfirewall import "C:\firewall-backup\before-lockdown.wfw"
param([switch]$Apply)
$ErrorActionPreference = "Stop"
$Office  = "86.98.53.196"       # the only address that may use Remote Desktop
$RdpPort = 42020
$RuleName = "CRM - Remote Desktop from office only"
$WebRule  = "CRM - website http and https (Caddy)"
# kept on: basic networking the server needs to keep its own address and talk to its gateway (not a service anyone can log in to)
$KeepGroups = @("Core Networking", "@FirewallAPI.dll,-25000")

# what is open now
$open = Get-NetFirewallRule -Direction Inbound -Enabled True -Action Allow |
        Where-Object { $_.DisplayName -notin $RuleName, $WebRule -and $_.Group -notin $KeepGroups -and $_.DisplayGroup -ne "Core Networking" }
"Incoming allow rules that would be switched off: $($open.Count)"
$open | Sort-Object DisplayGroup, DisplayName | ForEach-Object { "   - [{0}] {1}" -f $_.DisplayGroup, $_.DisplayName }
"Rules that would be added: '$RuleName'  TCP+UDP $RdpPort from $Office only"
"                           '$WebRule'  TCP 80 and 443 from anywhere"
"Default for all profiles: incoming BLOCK, outgoing ALLOW, firewall ON"

if (-not $Apply) { "PREVIEW ONLY. Nothing was changed. Run again with -Apply after the Owner says yes."; return }

# 1. backup of the whole firewall setup, to undo everything in one command
New-Item -ItemType Directory -Force "C:\firewall-backup" | Out-Null
netsh advfirewall export "C:\firewall-backup\before-lockdown.wfw" | Out-Null
"1. Backup saved: C:\firewall-backup\before-lockdown.wfw"

# 2. the office Remote Desktop rule FIRST, so the current session is never cut
Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $RdpPort -RemoteAddress $Office -Profile Any | Out-Null
New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Action Allow -Protocol UDP -LocalPort $RdpPort -RemoteAddress $Office -Profile Any | Out-Null
Get-NetFirewallRule -DisplayName $WebRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $WebRule -Direction Inbound -Action Allow -Protocol TCP -LocalPort 80,443 -Profile Any | Out-Null
"2. Office Remote Desktop rule and website rule (80, 443) added"

# 3. firewall on everywhere, incoming blocked unless a rule allows it, outgoing allowed
Set-NetFirewallProfile -All -Enabled True -DefaultInboundAction Block -DefaultOutboundAction Allow -NotifyOnListen False
"3. Firewall on, incoming blocked by default"

# 4. switch off every other incoming allow rule (they are kept, only disabled, so they can be switched back on)
$open | Disable-NetFirewallRule
"4. Switched off $($open.Count) other incoming rules"

# 5. what is left
"Incoming rules still on:"
Get-NetFirewallRule -Direction Inbound -Enabled True -Action Allow | Sort-Object DisplayName | ForEach-Object { "   - " + $_.DisplayName }
"Done. From the office, Remote Desktop to port $RdpPort must still work. From any other network it must be refused. Ports 80 and 443 are open for the website."

# Prepare the extra 100 GB disk for CRM backups as drive D:, with the folder D:\crm-backups (outside C:\crm).
# Only a NEW, EMPTY disk is touched: one that has never been set up (partition style RAW). Drive C: is never touched.
#
# HOW TO USE (on the server, PowerShell "Run as Administrator"), after the provider has attached the disk:
#   1. Preview, changes nothing:     .\add-backup-disk.ps1
#   2. Only after the Owner says yes: .\add-backup-disk.ps1 -Apply
param([switch]$Apply, [string]$Letter = "D", [string]$CrmUser = "crmsvc")
$ErrorActionPreference = "Stop"

"Disks on this server now:"
Get-Disk | Sort-Object Number | ForEach-Object {
    "   disk {0}: {1:N0} GB, {2}, {3}{4}" -f $_.Number, ($_.Size / 1GB), $_.PartitionStyle, $_.OperationalStatus, $(if ($_.IsBoot) { "  <- Windows (C:), never touched" } else { "" })
}
$new = @(Get-Disk | Where-Object { $_.PartitionStyle -eq "RAW" -and -not $_.IsBoot -and -not $_.IsSystem -and $_.Size -ge 90GB })
if ($new.Count -ne 1) {
    "STOP: expected exactly one new empty disk of about 100 GB, found $($new.Count). Nothing was changed."
    "If the disk is attached but shows 'Offline', the provider may need to bring it online, or ask before going on."
    return
}
$disk = $new[0]
$used = Get-Volume | Where-Object DriveLetter -eq $Letter
if ($used) { "STOP: drive letter ${Letter}: is already used (by $($used.FileSystemLabel) $($used.DriveType)). Run again with -Letter E. Nothing was changed."; return }
"The new disk is disk $($disk.Number), $([math]::Round($disk.Size / 1GB)) GB. It would become drive ${Letter}: named 'CRM-Backups' (NTFS), with the folder ${Letter}:\crm-backups."

if (-not $Apply) { "PREVIEW ONLY. Nothing was changed. Run again with -Apply after the Owner says yes."; return }

if ($disk.IsOffline) { Set-Disk -Number $disk.Number -IsOffline $false }
Initialize-Disk -Number $disk.Number -PartitionStyle GPT
New-Partition -DiskNumber $disk.Number -UseMaximumSize -DriveLetter $Letter | Format-Volume -FileSystem NTFS -NewFileSystemLabel "CRM-Backups" -Confirm:$false | Out-Null
"1. Disk set up as ${Letter}:"

$folder = "${Letter}:\crm-backups"
New-Item -ItemType Directory -Force $folder | Out-Null
# only Administrators, the system and the CRM user can open the backups; nobody else
icacls $folder /inheritance:r /grant:r "Administrators:(OI)(CI)F" "SYSTEM:(OI)(CI)F" | Out-Null
if (Get-LocalUser -Name $CrmUser -ErrorAction SilentlyContinue) { icacls $folder /grant "${CrmUser}:(OI)(CI)M" | Out-Null; "2. Folder $folder made; only Administrators, SYSTEM and $CrmUser can use it" }
else { "2. Folder $folder made; only Administrators and SYSTEM for now. Give $CrmUser access after that user exists: icacls $folder /grant ${CrmUser}:(OI)(CI)M" }
Get-Volume -DriveLetter $Letter | ForEach-Object { "Drive ${Letter}: {0:N0} GB free" -f ($_.SizeRemaining / 1GB) }

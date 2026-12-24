# Check list

Every check of the app, by ID. The tests compare this list with the code.

- **Original rule** is what the public script that inspired the check does, read from its text. It is evidence, not the target. The scripts are [XA-and-XD-HealthCheck](https://github.com/sacha81/XA-and-XD-HealthCheck) and [citrix-pvs-healthcheck](https://github.com/sacha81/citrix-pvs-healthcheck). They are not included here.
- **App rule** amends the original rule, normally because the original is faulty. Where the two conflict, the App rule wins. Every threshold and state it does not mention still applies.
- **Rule for every check:** a value that could not be read is `unknown`. It is never green, zero or left out. This wins over both rules.
- "Lines" gives line numbers in those scripts. For the PVS groups, `1909` is `Citrix-PVS-Farm-Health-toHTML.ps1` and `77` is `Citrix-PVS77-Farm-Health-toHTML.ps1`. All other groups refer to `XA-and-XD-HealthCheck.ps1`.

| Group | Area | Checks |
|---|---|---|
| SITE | Site and connection | 15 |
| DDC | Delivery Controllers | 23 |
| CC | Cloud Connectors | 20 |
| SF | StoreFront servers | 19 |
| LIC | Licensing | 26 |
| CAT | Machine catalogs | 15 |
| DG | Delivery groups | 18 |
| TAG | Tags | 3 |
| FAIL | Broker connection failures | 6 |
| HYP | Hypervisor connections | 9 |
| VDI | Single-session machines (VDI) | 48 |
| RDS | Multi-session machines | 58 |
| STK | Stuck sessions | 19 |
| ICA | Session protocol details | 8 |
| PVF | PVS farm | 5 |
| PVS | PVS servers | 10 |
| PVD | PVS vDisks | 10 |
| PVT | PVS target devices | 21 |
| OUT | Report and output features | 11 |
| PRO | User profile checks | 12 |
| NET | Network checks | 10 |
| LOG | Logon checks | 11 |
| HST | Session host samples | 8 |
| | **Total** | **385** |

## SITE: Site and connection

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| SITE-01 | Delivery Controller validation | onprem | Test-NetConnection to each DeliveryControllers entry on TCP 80 and 443; localhost is resolved to its FQDN | First healthy controller is used; script exits if none is healthy. As coded, only the last tested port (443) decides the result. | Each port result is kept; every required port must pass. | 347, 652-700 |
| SITE-02 | Citrix Cloud authentication | cloud | Set-XDCredentials / Get-XDAuthentication using CustomerID plus SecureClientFile or APIKey/SecretKey; POST https://api.cloud.com/cctrustoauth2/root/tokens/clients | info only (a precondition, no report cell) | Token is held in memory only and never logged. | 407-438, 514-650 |
| SITE-03 | Database | onprem | Get-BrokerDBConnection (null on cloud) | info only (report footer) |  | 3605 |
| SITE-04 | SiteName | both | Get-BrokerSite.Name; cloud ID from GET https://api.cloud.com/cvad/manage/me (Customers.Sites.Id) | info only; cloud adds "-"+site ID when AppendCCSiteIdToName is true |  | 3608, 3611-3617 |
| SITE-05 | ProductInternalVersion / ProductExternalVersion | cloud | GET https://&lt;customerid>.xendesktop.net/citrix/orchestration/api/ping/status (Get-CCOrchestrationStatus, 475-493) | info only |  | 3618-3623 |
| SITE-06 | Loaded Citrix snap-ins | both | PowerShell snap-in list | info only (log) |  | 3595-3598 |
| SITE-07 | LicenseServerName | both | Get-BrokerSite.LicenseServerName | info only (footer, not shown in cloud footer) |  | 3626 |
| SITE-08 | LicenseServerPort | both | Get-BrokerSite.LicenseServerPort | info only |  | 3628 |
| SITE-09 | LicenseEdition | both | Get-BrokerSite.LicenseEdition; label map PLT Premium, ENT Advanced, ADV Advanced, STD Standard, APP App | info only |  | 3630-3634 |
| SITE-10 | LicenseModel | both | Get-BrokerSite.LicenseModel | info only |  | 3635 |
| SITE-11 | LicensingGracePeriodActive | both | Get-BrokerSite.LicensingGracePeriodActive | info only here (blank becomes False); judged in the LAS Status row as GracePeriodActive |  | 3637 |
| SITE-12 | LicensingGraceHoursLeft | both | Get-BrokerSite.LicensingGraceHoursLeft | info only here (blank becomes "n/a"); judged in the LAS Status row as GraceHoursLeft |  | 3642 |
| SITE-13 | ConnectionLeasingEnabled | both | Get-BrokerSite.ConnectionLeasingEnabled | info only |  | 3647 |
| SITE-14 | LocalHostCacheEnabled | both | Get-BrokerSite.LocalHostCacheEnabled | info only |  | 3649 |
| SITE-15 | Maintenance mode audit | both | Get-LogLowLevelOperation, last MaintenanceModeActionsFromPastinDays (30) days, batches of maxmachines, PropertyName in MAINTENANCEMODE, INMAINTENANCEMODE, MaintenanceMode; fields User, PropertyName, TargetType, TargetName, NewValue, PreviousValue, StartTime, EndTime | info only; supplies the user name shown in other maintenance-mode cells |  | 3654-3703 |

## DDC: Delivery Controllers

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| DDC-01 | ControllerVersion | onprem | Get-BrokerController.ControllerVersion | info only (log and report title) |  | 3716-3720 |
| DDC-02 | IPv4Address | onprem | [System.Net.Dns]::GetHostAddresses | info only (NEUTRAL); DNS lookup failure gives no cell and raises row severity to Warning |  | 3731-3746 |
| DDC-03 | Ping | onprem | .NET System.Net.NetworkInformation.Ping, timeout 200 ms, up to 3 tries 1 s apart (Test-Ping 1398) | good: SUCCESS; otherwise NORMAL (grey), never warning or error | No reply is unknown and other checks still run. A server that fails ping always stays in the report. | 3748-3756 |
| DDC-04 | XDPing | onprem | Raw TCP socket to port 80, POST /Citrix/CdsController/IRegistrar with Expect: 100-continue, 5000 ms receive timeout, IPv4 only (function XDPing 3188-3270) | good: reply starts with "HTTP/1.1 100 Continue"; error ("FAILED"): anything else |  | 3758-3769 |
| DDC-05 | State | onprem | Get-BrokerController.State | good: "Active"; error: anything else |  | 3773-3781 |
| DDC-06 | DesktopsRegistered | onprem | Get-BrokerController.DesktopsRegistered | info only |  | 3783-3786 |
| DDC-07 | ActiveSiteServices | onprem | Get-BrokerController.ActiveSiteServices | info only |  | 3788-3791 |
| DDC-08 | CSEnabled | onprem | WinRM: Get-Service CSFalconService; Get-CimInstance Win32_SystemDriver CSAgent; registry HKLM:\SYSTEM\CrowdStrike\{9b03c1d9-3138-44ed-9fae-d9f4c034b88d}\{16e0423f-7058-48c9-a204-725362b67639}\Default value AG | Needs ShowCrowdStrikeTests=1 and WinRM. good: service running AND driver running AND AID not empty; warning: otherwise; no cell if not installed; null result raises row severity to Error |  | 3793-3829 (function 2853-3045) |
| DDC-09 | CSGroupTags | onprem | WinRM: CrowdStrike registry key value GroupingTags | info only |  | 3793-3829 |
| DDC-10 | CSVersion | onprem | WinRM: 64-bit and 32-bit Uninstall registry keys, DisplayName -match "CrowdStrike Windows Sensor", used only if exactly 1 match | info only (log/syslog) |  | 3793-3829 |
| DDC-11 | CSCID | onprem | WinRM: CrowdStrike registry key value CU | info only (log/syslog) |  | 3793-3829 |
| DDC-12 | CSAID | onprem | WinRM: CrowdStrike registry key value AG | info only (log/syslog), "Missing" if empty; an empty value makes CSEnabled a warning |  | 3793-3829 |
| DDC-13 | AvgCPU | onprem | Win32_Processor.LoadPercentage via CIM/WinRM (30 s timeout) or WMI/DCOM | good: &lt;75; warning: &lt;85; error: >=85 (&lt;95 logged high, 101 shown as "Err", else critical). Row severity is not raised | Average of 5 samples, 1 s apart. Failed query is unknown. | 3835-3844 |
| DDC-14 | LogicalProcessors | onprem | Win32_Processor.NumberOfLogicalProcessors, summed | info (NEUTRAL): >1; warning: =1; otherwise no cell ("Unable to detect") |  | 3846-3855 |
| DDC-15 | Sockets | onprem | Count of Win32_Processor instances | info only, shown if >0 |  | 3856-3861 |
| DDC-16 | CoresPerSocket | onprem | Win32_Processor.NumberOfLogicalProcessors of the last socket (logical, not physical cores) | info only, shown if >0 | Uses physical cores, not logical processors. | 3862-3867 |
| DDC-17 | MemUsg | onprem | Win32_OperatingSystem TotalVisibleMemorySize, FreePhysicalMemory | good: &lt;75; warning: &lt;85; error: >=85 (&lt;95 high, 101 "Err", else critical); null raises row severity to Error | Failed query is unknown, never 0 % or green. | 3873-3885 |
| DDC-18 | TotalPhysicalMemoryinGB | onprem | Sum of Win32_PhysicalMemory.Capacity | info (NEUTRAL): >=4; warning: >=2 and &lt;4; error: &lt;2 |  | 3887-3900 |
| DDC-19 | &lt;disk>Freespace | onprem | Win32_LogicalDisk (DriveType=3) Size, FreeSpace for each diskLettersControllers entry (C,D) | good: free % >15; error: =0 ("Err"); error: &lt;5; warning: &lt;15; otherwise error (integer value exactly 15); null raises row severity to Error | 15 % or more ok; 5 % to under 15 % warning; under 5 % error. Unreadable drive is unknown. Keyed by its own drive letter. | 3902-3922 |
| DDC-20 | OSCaption | onprem | Win32_OperatingSystem.Caption | info only when read; error if the query fails |  | 3924-3941 |
| DDC-21 | OSBuild | onprem | Win32_OperatingSystem.Version | info only when read; error if the query fails |  | 3924-3941 |
| DDC-22 | Uptime | onprem | Win32_OperatingSystem.LastBootUpTime | warning: days &lt; minUpTimeDaysDDC (1); good: otherwise; null raises row severity to Error ("WinRM or WMI connection failed") |  | 3943-3957 |
| DDC-23 | SiteName | onprem | Get-BrokerSite.Name | info only |  | 3960 |

## CC: Cloud Connectors

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| CC-01 | IPv4Address | cloud | [System.Net.Dns]::GetHostAddresses | info only; DNS failure gives no cell and row severity Warning |  | 4010-4025 |
| CC-02 | Ping | cloud | .NET Ping, timeout 200 ms, up to 3 tries | good: SUCCESS; otherwise NORMAL (grey), never warning or error | No reply is unknown and other checks still run. A server that fails ping always stays in the report. | 4027-4035 |
| CC-03 | XDPing | cloud | Raw TCP port 80, POST /Citrix/CdsController/IRegistrar with Expect: 100-continue | good: reply starts with "HTTP/1.1 100 Continue"; error: "FAILED" |  | 4037-4048 |
| CC-04 | CitrixServices | cloud | Invoke-Command Get-Service, Name -ilike "Citrix*", StartType Automatic, Status not Running | good: none stopped ("OK"); warning: any stopped (names listed); warning: "Cannot connect via WinRM"; exception gives no cell and row severity Error | Stopped automatic service is an error and is named. Failed query is unknown. | 4052-4080 |
| CC-05 | CSEnabled | cloud | WinRM: Get-Service CSFalconService; Win32_SystemDriver CSAgent; CrowdStrike registry key value AG | Needs ShowCrowdStrikeTests=1 and WinRM. good: service running AND driver running AND AID not empty; warning: otherwise; no cell if not installed; null result row severity Error |  | 4082-4118 |
| CC-06 | CSGroupTags | cloud | WinRM: CrowdStrike registry key value GroupingTags | info only |  | 4082-4118 |
| CC-07 | CSVersion | cloud | WinRM: Uninstall registry keys | info only (log/syslog) |  | 4082-4118 |
| CC-08 | CSCID | cloud | WinRM: CrowdStrike registry key value CU | info only (log/syslog) |  | 4082-4118 |
| CC-09 | CSAID | cloud | WinRM: CrowdStrike registry key value AG | info only (log/syslog), "Missing" if empty |  | 4082-4118 |
| CC-10 | AvgCPU | cloud | Win32_Processor.LoadPercentage via CIM/WinRM or WMI | good: &lt;75; warning: &lt;85; error: >=85 (101 shown as "Err"). Row severity is not raised | Average of 5 samples, 1 s apart. Failed query is unknown. | 4124-4133 |
| CC-11 | LogicalProcessors | cloud | Win32_Processor.NumberOfLogicalProcessors | info: >1; warning: =1; otherwise no cell |  | 4135-4144 |
| CC-12 | Sockets | cloud | Count of Win32_Processor instances | info only, shown if >0 |  | 4145-4150 |
| CC-13 | CoresPerSocket | cloud | Win32_Processor.NumberOfLogicalProcessors | info only, shown if >0 | Uses physical cores, not logical processors. | 4151-4156 |
| CC-14 | MemUsg | cloud | Win32_OperatingSystem TotalVisibleMemorySize, FreePhysicalMemory | good: &lt;75; warning: &lt;85; error: >=85 (101 "Err"); null row severity Error | Failed query is unknown, never 0 % or green. | 4162-4174 |
| CC-15 | TotalPhysicalMemoryinGB | cloud | Win32_PhysicalMemory.Capacity | info: >=4; warning: >=2 and &lt;4; error: &lt;2 |  | 4176-4189 |
| CC-16 | &lt;disk>Freespace | cloud | Win32_LogicalDisk (DriveType=3) for each diskLettersControllers entry (C,D) | good: free % >15; error: =0 ("Err"); error: &lt;5; warning: &lt;15; otherwise error (integer value exactly 15); null row severity Error | 15 % or more ok; 5 % to under 15 % warning; under 5 % error. Unreadable drive is unknown. Keyed by its own drive letter. | 4191-4211 |
| CC-17 | OSCaption | cloud | Win32_OperatingSystem.Caption | info only when read; error if the query fails |  | 4213-4230 |
| CC-18 | OSBuild | cloud | Win32_OperatingSystem.Version | info only when read; error if the query fails |  | 4213-4230 |
| CC-19 | Uptime | cloud | Win32_OperatingSystem.LastBootUpTime | warning: days &lt; minUpTimeDaysDDC (1); good: otherwise; null row severity Error |  | 4232-4246 |
| CC-20 | SiteName | cloud | Get-BrokerSite.Name | info only |  | 4249 |

## SF: StoreFront servers

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| SF-01 | IPv4Address | both | [System.Net.Dns]::GetHostAddresses | info only; DNS failure gives no cell and row severity Warning |  | 4299-4314 |
| SF-02 | Ping | both | .NET Ping, timeout 200 ms, up to 3 tries | good: SUCCESS; otherwise NORMAL (grey), never warning or error | No reply is unknown and other checks still run. A server that fails ping always stays in the report. | 4316-4324 |
| SF-03 | CitrixServices | both | Invoke-Command Get-Service, Name -ilike "Citrix*" or -like "W3SVC*", StartType Automatic, Status not Running | good: none stopped ("OK"); warning: any stopped (names listed); warning: "Cannot connect via WinRM"; exception gives no cell and row severity Error | Stopped automatic service is an error and is named. Failed query is unknown. | 4328-4356 |
| SF-04 | CSEnabled | both | WinRM: Get-Service CSFalconService; Win32_SystemDriver CSAgent; CrowdStrike registry key value AG | Needs ShowCrowdStrikeTests=1 and WinRM. good: service running AND driver running AND AID not empty; warning: otherwise; no cell if not installed; null result row severity Error |  | 4358-4394 |
| SF-05 | CSGroupTags | both | WinRM: CrowdStrike registry key value GroupingTags | info only |  | 4358-4394 |
| SF-06 | CSVersion | both | WinRM: Uninstall registry keys | info only (log/syslog) |  | 4358-4394 |
| SF-07 | CSCID | both | WinRM: CrowdStrike registry key value CU | info only (log/syslog) |  | 4358-4394 |
| SF-08 | CSAID | both | WinRM: CrowdStrike registry key value AG | info only (log/syslog), "Missing" if empty |  | 4358-4394 |
| SF-09 | AvgCPU | both | Win32_Processor.LoadPercentage via CIM/WinRM or WMI | good: &lt;75; warning: &lt;85; error: >=85 (101 shown as "Err"). Row severity is not raised | Average of 5 samples, 1 s apart. Failed query is unknown. | 4400-4409 |
| SF-10 | LogicalProcessors | both | Win32_Processor.NumberOfLogicalProcessors | info: >1; warning: =1; otherwise no cell |  | 4411-4420 |
| SF-11 | Sockets | both | Count of Win32_Processor instances | info only, shown if >0 |  | 4421-4426 |
| SF-12 | CoresPerSocket | both | Win32_Processor.NumberOfLogicalProcessors | info only, shown if >0 | Uses physical cores, not logical processors. | 4427-4432 |
| SF-13 | MemUsg | both | Win32_OperatingSystem TotalVisibleMemorySize, FreePhysicalMemory | good: &lt;75; warning: &lt;85; error: >=85 (101 "Err"); null row severity Error | Failed query is unknown, never 0 % or green. | 4438-4450 |
| SF-14 | TotalPhysicalMemoryinGB | both | Win32_PhysicalMemory.Capacity | info: >=4; warning: >=2 and &lt;4; error: &lt;2 |  | 4452-4465 |
| SF-15 | &lt;disk>Freespace | both | Win32_LogicalDisk (DriveType=3) for each diskLettersControllers entry (C,D) | good: free % >15; error: =0 ("Err"); error: &lt;5; warning: &lt;15; otherwise error (integer value exactly 15); null row severity Error | 15 % or more ok; 5 % to under 15 % warning; under 5 % error. Unreadable drive is unknown. Keyed by its own drive letter. | 4467-4487 |
| SF-16 | OSCaption | both | Win32_OperatingSystem.Caption | info only when read; error if the query fails |  | 4489-4506 |
| SF-17 | OSBuild | both | Win32_OperatingSystem.Version | info only when read; error if the query fails |  | 4489-4506 |
| SF-18 | Uptime | both | Win32_OperatingSystem.LastBootUpTime | warning: days &lt; minUpTimeDaysDDC (1); good: otherwise; null row severity Error |  | 4508-4522 |
| SF-19 | SiteName | both | Get-BrokerSite.Name | info only |  | 4525 |

## LIC: Licensing

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| LIC-01 | License server reachability | onprem | CIM ROOT\CitrixLicensing class Citrix_GT_License_Pool filtered by CTXLicenseMode; then Get-LicCertificate, Get-LicLasInventory and Get-LicInventory on https://&lt;licenseserver>:8083/ | info only; if both fail, the LAS status row shows LASConnected = ERROR 'Inaccessible'. The whole section is skipped in cloud mode or if ShowCTXLicense is not 1. |  | 4560-4735 |
| LIC-02 | Customer Success Services (CSS) date | onprem | Get-BrokerSite LicensingBurnInDate, or LicensingBurnIn parsed as "yyyy.MMdd" | info only (log) | Info only. This is the minimum support date the installed version needs, not an expiry date. | 4575-4589 |
| LIC-03 | LicenseServer [classic] | onprem | Get-BrokerSite.LicenseServerName | info only |  | 4594-4629 |
| LIC-04 | Count [classic] | onprem | CIM ROOT\CitrixLicensing Citrix_GT_License_Pool, PLD in CTXLicenseMode; Count minus Overdraft for the Licence row | info only |  | 4594-4629 |
| LIC-05 | InUse [classic] | onprem | Citrix_GT_License_Pool InUseCount; Licence row uses min(InUseCount, Count - Overdraft) | No rule at collection; later passes through the shared InUse rule (4756-4765), where with no Quantity it stays NEUTRAL | None available is an error for every licence source. | 4594-4629, 4756-4765 |
| LIC-06 | Available [classic] | onprem | Citrix_GT_License_Pool pooled available count | No rule at collection; shared rule 4767-4773 gives error only if &lt;=0 and Quantity >0, else good | None available is an error for every licence source. | 4594-4629, 4767-4773 |
| LIC-07 | LicenseServer [LAS/inventory] | onprem | Get-LicCertificate, Get-LicLasInventory against https://&lt;licserver>:8083/; fallback Get-LicInventory | info only |  | 4634-4794 |
| LIC-08 | Product [LAS/inventory] | onprem | Get-LicLasInventory or Get-LicInventory | info only |  | 4740-4794 |
| LIC-09 | Edition [LAS/inventory] | onprem | Get-LicLasInventory or Get-LicInventory | info only |  | 4740-4794 |
| LIC-10 | LicenseType [LAS/inventory] | onprem | Get-LicLasInventory or Get-LicInventory | info only |  | 4740-4794 |
| LIC-11 | Quantity [LAS/inventory] | onprem | Get-LicLasInventory or Get-LicInventory | info only; with LicLasDoubleCount shows "* 2x contracted qty (actual: n)" |  | 4740-4794 |
| LIC-12 | InUse [LAS/inventory] | onprem | Get-LicLasInventory or Get-LicInventory | realQty = Quantity, or Quantity/2 if LicLasDoubleCount. error: realQty>0 and InUse >= realQty; warning: InUse >= int(realQty*0.9); otherwise info (NEUTRAL) | None available is an error for every licence source. | 4756-4765 |
| LIC-13 | Available [LAS/inventory] | onprem | Get-LicLasInventory or Get-LicInventory | error: Available &lt;=0 and Quantity>0; good: otherwise | None available is an error for every licence source. | 4767-4773 |
| LIC-14 | ExpirationDate [LAS/inventory] | onprem | Get-LicLasInventory or Get-LicInventory expiry date | error: days &lt;0 (expired); error: days &lt;= LicExpiryErrorDays (30); warning: days &lt;= LicExpiryWarnDays (90); good: otherwise; no date NEUTRAL "N/A" | Already expired is an error. | 4775-4788 |
| LIC-15 | SubAdvDate [LAS/inventory] | onprem | Get-LicLasInventory or Get-LicInventory | info only on product rows | Already expired is an error. | 4791 |
| LIC-16 | LAS Status identity cells [LAS Status row] | onprem | Get-BrokerSite values and constants | info only; row created if LAS is enabled OR no licence results were found |  | 4799-4856 |
| LIC-17 | InUse [LAS Status row] | onprem | Get-BrokerSite.LicensedSessionsActive | info only | None available is an error for every licence source. | 4849-4856 |
| LIC-18 | SubAdvDate [LAS Status row] | onprem | LAS certificate/inventory data from the licensing SDK | warning: days &lt;0 (expired); error: days &lt;= LicSubAdvErrorDays (3); warning: days &lt;= LicSubAdvWarnDays (10); good: otherwise; N/A NEUTRAL | Already expired is an error. Never fall back to LicensingBurnInDate (LIC-02); no date is unknown. | 4857-4869 |
| LIC-19 | GracePeriodActive [LAS Status row] | onprem | Get-BrokerSite.LicensingGracePeriodActive | good: False; error: otherwise |  | 4871-4875 |
| LIC-20 | GraceHoursLeft [LAS Status row] | onprem | Get-BrokerSite.LicensingGraceHoursLeft | info: "n/a"; warning: any other value |  | 4876-4878 |
| LIC-21 | LASConnected [LAS Status row] | onprem | Licensing SDK connection on https port 8083; Get-BrokerController.LasConnectionStatus | good: SDK connected and status "OK"; warning: SDK connected and other status; error: not connected ("Inaccessible") | Unknown, not an error, when the site does not use LAS. | 4880-4882 |
| LIC-22 | ActivationStatus [LAS Status row] | onprem | Get-BrokerController.LasActivationStatus | good: matches 'Activat'; info: "N/A"; warning: otherwise |  | 4884-4886 |
| LIC-23 | ActivationExpiry [LAS Status row] | onprem | Get-BrokerController.LasActivationExpiry | error: days &lt;0; error: days &lt;= LicActivErrorDays (3); warning: days &lt;= LicActivWarnDays (10); good: otherwise; N/A NEUTRAL | Already expired is an error. | 4888-4900 |
| LIC-24 | Licence alert banner | onprem | LAS inventory expiry dates; needs ShowCTXLicense=1 and LAS enabled | red: days &lt;0 or &lt;= LicExpiryErrorDays (30); orange: days &lt;= LicExpiryWarnDays (90); otherwise no banner |  | 3327-3354 (called near 8134) |
| LIC-25 | License expiry banner [Report /] | onprem | LAS licence inventory ExpirationDate (dd/MM/yyyy) via writeHtmlLicenseAlert; needs ShowCTXLicense=1, LAS enabled and data | Expired (&lt;0 days) or &lt;= LicExpiryErrorDays (30) ERROR; &lt;= LicExpiryWarnDays (90) WARNING; else no banner. N/A, blank and unparseable dates skipped. |  | 8132-8138 (function 3327) |
| LIC-26 | LAS double count note (LicLasDoubleCount) | onprem | XML LicLasDoubleCount; LAS inventory quantity | info only itself. When true the quantity shows '* 2x contracted qty (actual: n/2)' and the usage verdict is judged against half the quantity. |  | 4676-4677, 4757 |

## CAT: Machine catalogs

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| CAT-01 | AssignedToUser | both | Get-BrokerCatalog.AssignedCount | info only |  | 4969-4973 |
| CAT-02 | NotToUserAssigned | both | Get-BrokerCatalog.UnassignedCount | info only |  | 4975-4979 |
| CAT-03 | AssignedToDG | both | Get-BrokerCatalog.UsedCount | info only |  | 4981-4985 |
| CAT-04 | Unassigned | both | Get-BrokerCatalog.AvailableUnassignedCount | info (NEUTRAL): 0; warning: otherwise |  | 4987-4997 |
| CAT-05 | MinimumFunctionalLevel | both | Get-BrokerCatalog.MinimumFunctionalLevel | info only |  | 4999-5002 |
| CAT-06 | AllocationType | both | Get-BrokerCatalog.AllocationType | info only |  | 5004-5007 |
| CAT-07 | ProvisioningType | both | Get-BrokerCatalog.ProvisioningType | info only |  | 5009-5012 |
| CAT-08 | MCS details logged only | both | Get-ProvScheme | info only (log) |  | 5035-5068 |
| CAT-09 | UsedMCSSnapshot | both | Get-ProvScheme.MasterImageVM, path trimmed | info only | Exact prefix and suffix are removed. | 5069-5081 |
| CAT-10 | MasterImageVMDate | both | Get-ProvScheme.MasterImageVMDate | warning: older than 90 days (hard-coded); info (NEUTRAL): otherwise; blank gives no cell | Unparsable date is unknown. | 5082-5098 |
| CAT-11 | UseFullDiskClone | both | Get-ProvScheme.UseFullDiskCloneProvisioning | info only |  | 5099 |
| CAT-12 | UseWriteBackCache | both | Get-ProvScheme.UseWriteBackCache | info only |  | 5100 |
| CAT-13 | WriteBackCacheMemSize | both | Get-ProvScheme.WriteBackCacheMemorySize | info only; always blank because of a variable name bug | Value is shown (always blank in the original). | 5025, 5075, 5101 |
| CAT-14 | RecommendedMinimumFunctionalLevel | both | Group-BrokerMachine -Property AgentVersion mapped through a built-in version table (854-898: 2206-2603 L7_34, 2106-2203 L7_30, 2003-2103 L7_25, 1811-1912 L7_20, 7.9-1808 L7_9, 7.8 L7_8, 7.7 L7_7, 7.6 L7_6, 7.0-7.5 L7, 5.6 L5) | warning: lowest supported level > current level (recommended level shown); otherwise info (NEUTRAL), including "Unable to determine" and "No machines in this catalog" |  | 5106-5148 |
| CAT-15 | SiteName | both | Get-BrokerSite.Name | info only |  | 5151 |

## DG: Delivery groups

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| DG-01 | PublishedName | both | Get-BrokerDesktopGroup.PublishedName | info only |  | 5244-5247 |
| DG-02 | TotalMachines | both | Get-BrokerDesktopGroup.TotalDesktops | info only |  | 5249-5252 |
| DG-03 | DesktopsAvailable | both | Get-BrokerDesktopGroup.DesktopsAvailable | info only |  | 5254-5257 |
| DG-04 | DesktopKind | both | Get-BrokerDesktopGroup.DesktopKind | info only |  | 5259-5262 |
| DG-05 | SessionSupport | both | Get-BrokerDesktopGroup.SessionSupport | info only |  | 5264-5267 |
| DG-06 | ShutdownAfterUse | both | Get-BrokerDesktopGroup.ShutdownDesktopsAfterUse | error: MultiSession and true; info (NEUTRAL): otherwise |  | 5269-5279 |
| DG-07 | MinimumFunctionalLevel | both | Get-BrokerDesktopGroup.MinimumFunctionalLevel | info only |  | 5281-5284 |
| DG-08 | DesktopsInUse | both | Get-BrokerDesktopGroup.DesktopsInUse | info only; "N/A" for MultiSession |  | 5286-5294 |
| DG-09 | DesktopsFree | both | Get-BrokerDesktopGroup DesktopsAvailable - DesktopsInUse | Only for shared single-session groups. good: >0; good "N/A": &lt;0; warning: 0; all other groups NEUTRAL "N/A" | Not reduced twice by desktops already in use. | 5296-5314 |
| DG-10 | Enabled | both | Get-BrokerDesktopGroup.Enabled | good: true; warning: "FALSE" |  | 5317-5320 |
| DG-11 | MaintenanceMode | both | Get-BrokerDesktopGroup.InMaintenanceMode, MetadataMap MaintenanceModeMessage, maintenance audit | warning: on ("ON, user, message"); good: "OFF" |  | 5322-5349 |
| DG-12 | DesktopsUnregistered | both | Get-BrokerDesktopGroup.DesktopsUnregistered | warning: >0 and group not in maintenance; info (NEUTRAL): >0 and in maintenance; good: otherwise |  | 5351-5366 |
| DG-13 | DesktopsPowerStateUnknown | both | Get-BrokerMachine -Filter "PowerState -eq 'Unknown'" | good: 0; error: otherwise |  | 5368-5383 |
| DG-14 | DesktopsNotUsedLast90Days | both | Get-BrokerMachine filter LastConnectionTime -lt '-90' (hard-coded) | good: 0; warning: otherwise |  | 5385-5398 |
| DG-15 | PercentageOfMachinesInMaintMode | both | Group-BrokerMachine -Property InMaintenanceMode | good: 0; warning: >0 and &lt;50.00; error: >=50 |  | 5400-5437 |
| DG-16 | MachinesInMaintMode | both | Group-BrokerMachine -Property InMaintenanceMode | Judged on the percentage. good: 0; warning: >0 and &lt;50.00; error: >=50 |  | 5400-5437 |
| DG-17 | RecommendedMinimumFunctionalLevel | both | Group-BrokerMachine -Property AgentVersion mapped through the built-in version table | warning: lowest supported level > current level; otherwise info (NEUTRAL), including "Unable to determine" and "No machines in this group" |  | 5439-5481 |
| DG-18 | SiteName | both | Get-BrokerSite.Name | info only |  | 5484 |

## TAG: Tags

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| TAG-01 | Tag | both | Get-BrokerTag.Name, matched by wildcard to ExcludedTags | info only (log; no report table) |  | 5517-5580 |
| TAG-02 | Description | both | Get-BrokerTag.Description | info only (log) |  | 5517-5580 |
| TAG-03 | SiteName (per tag) | both | Get-BrokerTag | info only (NORMAL). No HTML table and no syslog output is produced for tags. |  | 5517-5575 |

## FAIL: Broker connection failures

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| FAIL-01 | ConnectionFailureOnMachine | both | Get-BrokerConnectionLog MachineDNSName, last BrokerConnectionFailuresinHours (12) hours, ConnectionFailureReason not 'None' and not null | info only. Table shown when ShowBrokerConnectionFailuresTable = 1; excluded catalogs, groups and tags are skipped. | Every failure is a row, not only the last per machine. | 5585-5649 |
| FAIL-02 | BrokeringTime | both | Get-BrokerConnectionLog, last BrokerConnectionFailuresinHours (12) hours | info only |  | 5620 |
| FAIL-03 | ConnectionFailureReason | both | Get-BrokerConnectionLog.ConnectionFailureReason not 'None' or null | warning: always (SessionPreparation, RegistrationTimeout, ConnectionTimeout, Licensing, Ticketing, Other) |  | 5624-5635 |
| FAIL-04 | BrokeringUserName | both | Get-BrokerConnectionLog.BrokeringUserName | info only |  | 5637 |
| FAIL-05 | BrokeringUserUPN | both | Get-BrokerConnectionLog.BrokeringUserUPN | info only |  | 5641 |
| FAIL-06 | SiteName | both | Get-BrokerSite.Name | info only |  | 5646 |

## HYP: Hypervisor connections

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| HYP-01 | HypervisorConnection | both | Get-BrokerHypervisorConnection.Name | info only |  | 5702-5704 |
| HYP-02 | State | both | Get-BrokerHypervisorConnection.State, maintenance audit | info (NEUTRAL): "On"; warning: "InMaintenanceMode" (user and reason shown); error: otherwise |  | 5706-5735 |
| HYP-03 | IsReady | both | Get-BrokerHypervisorConnection.IsReady | info (NEUTRAL): true; error: otherwise |  | 5737-5743 |
| HYP-04 | MachineCount | both | Get-BrokerHypervisorConnection.MachineCount | info only |  | 5745 |
| HYP-05 | FaultState | both | Get-BrokerHypervisorConnection.FaultState | info (NEUTRAL): "None" or blank; error: otherwise |  | 5748-5760 |
| HYP-06 | FaultReason | both | Get-BrokerHypervisorConnection.FaultReason | info only |  | 5761 |
| HYP-07 | TimeFaultStateEntered | both | Get-BrokerHypervisorConnection.TimeFaultStateEntered | info only |  | 5769 |
| HYP-08 | FaultStateDuration | both | Get-BrokerHypervisorConnection.FaultStateDuration | info only |  | 5777 |
| HYP-09 | SiteName | both | Get-BrokerSite.Name | info only |  | 5787 |

## VDI: Single-session machines (VDI)

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| VDI-01 | Invalid computer object | both | Get-BrokerMachine.DNSName, filter SessionSupport -eq 'SingleSession' | blank name raises row severity to Error ("invalid computer object"); otherwise no output |  | 5873-5881 |
| VDI-02 | IPv4Address | both | [System.Net.Dns]::GetHostAddresses | info only; DNS failure raises row severity to Warning |  | 5883-5900 |
| VDI-03 | CatalogName | both | Get-BrokerMachine.CatalogName | info only |  | 5902-5905 |
| VDI-04 | DeliveryGroup | both | Get-BrokerMachine.DesktopGroupName | info (NEUTRAL): set; warning: blank |  | 5907-5917 |
| VDI-05 | PowerState | both | Get-BrokerMachine.PowerState | good: On or Unmanaged; info (NEUTRAL): Off; error: otherwise |  | 5919-5932 |
| VDI-06 | Ping | both | .NET Ping, timeout 200 ms, up to 3 tries | Only if PowerState is On, Unknown or Unmanaged. good: SUCCESS; otherwise NORMAL (grey) | No reply is unknown and other checks still run. A server that fails ping always stays in the report. | 5939-5946 |
| VDI-07 | WinRM | both | Test-WSMan -Authentication Default; needs a returned OS version other than 0.0.0 (IsWinRMAccessible 1437) | good: true; warning: false |  | 5948-5957 |
| VDI-08 | WMI | both | [WMI]"\\host\root\cimv2" in a background job with a 20 s timeout | good: true; warning: false |  | 5959-5968 |
| VDI-09 | UNC | both | Directory.Exists on \\host\C$ over SMB, function default timeout 1000 ms | good: true; warning: false |  | 5970-5979 |
| VDI-10 | Uptime | both | Win32_OperatingSystem.LastBootUpTime via WinRM or WMI | error: days > maxUpTimeDays*3 (21); warning: days > maxUpTimeDays (7); good: otherwise; null raises row severity to Error |  | 5989-6016 (crosses the range end) |
| VDI-11 | LogicalProcessors | both | Win32_Processor.NumberOfLogicalProcessors summed (Get-CpuConfigAndUsage) | >1 NEUTRAL; ==1 WARNING; otherwise no cell. Null CPU result: machine counted as error. |  | 6018-6051 (function 1599) |
| VDI-12 | Sockets | both | Count of Win32_Processor instances | info only (NEUTRAL when > 0) |  | 6035-6040 |
| VDI-13 | CoresPerSocket | both | Win32_Processor.NumberOfLogicalProcessors of the last socket returned | info only (NEUTRAL when > 0) | Uses physical cores, not logical processors. | 6041-6046 |
| VDI-14 | TotalPhysicalMemoryinGB | both | Sum of Win32_PhysicalMemory.Capacity (Get-TotalPhysicalMemory; returns 0 on failure) | >=4 NEUTRAL; >=2 WARNING; else ERROR (a failed read gives 0, so ERROR) |  | 6053-6071 (function 1672) |
| VDI-15 | OSCaption | both | Win32_OperatingSystem.Caption (Get-OSVersion) | NEUTRAL when read successfully, otherwise ERROR; null result counts as an error with no cell |  | 6073-6096 (function 1764) |
| VDI-16 | OSBuild | both | Win32_OperatingSystem Version/BuildNumber (Get-OSVersion) | NEUTRAL when read successfully, otherwise ERROR; null result counts as an error with no cell |  | 6073-6096 |
| VDI-17 | IsPVS | both | Newest \\host\c$\*Personality.ini by LastWriteTime; Personality.ini containing 'WriteCacheType=' (Get-PersonalityInfo). Needs UNC. | SUCCESS when true; no fault state |  | 6098-6110 (function 2320) |
| VDI-18 | WriteCacheType | both | WriteCacheType value in \\host\c$\Personality.ini | 9 (RAM with overflow to HD) SUCCESS; 3 (device RAM) WARNING; 4 (device hard disk) WARNING; 0 (private mode R/W), 1 (PVS server HD), 7 (PVS server HD persistent), 8 (device HD persistent) and any unknown value ERROR; N/A NEUTRAL | 12 is judged as 9, 10 as 0 and 11 as 7 (the async forms). Any other unlisted value is unknown with its number. | 6112 (function 2320-2464) |
| VDI-19 | PVSvDiskName | both | DiskName in Personality.ini | info only |  | 6113 |
| VDI-20 | IsMCS | both | 'ListOfDDCs=' in MCSPersonality.ini, or in Personality.ini when it has no WriteCacheType. Column shown if ShowMCSColumns=1. | SUCCESS when true; no fault state |  | 6118 |
| VDI-21 | DiskMode | both | DiskMode in Personality.ini / MCSPersonality.ini; S shown as Standard, P as Private | info only |  | 6122 |
| VDI-22 | WCdrivefreespace | both | Win32_LogicalDisk (DriveType 3) for PvsWriteCacheDrive or MCSIOWriteCacheDrive (default D), only when the volume label is MCSWCDisk, WCDisk, Cache, WriteCache, Write Cache, CacheDisk or WRcache (Get-WriteCacheDriveInfo) | Free % rounded to integer: >=15 SUCCESS; >=10 and &lt;15 WARNING; &lt;10 ERROR, or WARNING if FlagWCErrorAsWarning (default true). Drive or label not found = 'Failed to connect', ERROR or WARNING by the same flag; for MCS this is shown as NEUTRAL 'N/A'. Query exception = NEUTRAL N/A. | No write cache expected: not_applicable. Expected but the query failed: unknown. Expected, query succeeded and the drive or label is absent: error, or warning if FlagWCErrorAsWarning. "Expected" means PVS write cache type 4, 8 or 9 (or 12), or an MCS catalog with UseWriteBackCache on (CAT-12). | 6128-6149 (function 2465) |
| VDI-23 | vhdxSize_inGB | both | UNC file length: \\host\&lt;drive>$\vdiskdif.vhdx (PVS) or mcsdif.vhdx (MCSIO) | Size as % of maximum (PVSWriteCacheMaxSizeInGB 40, MCSIOWriteCacheMaxSizeInGB 80): &lt;50% SUCCESS; &lt;80% WARNING; >=80% ERROR, or WARNING if FlagWCErrorAsWarning (default true). N/A is NEUTRAL; file that cannot be reached counts as an error. |  | 6151-6193 |
| VDI-24 | NvidiaDriverVer | both | DCOM CIM session, namespace root\CIMV2\NV, classes Gpu and System (verDisplayDriver) (Get-NvidiaDetails). Column shown if ShowNvidiaColumns=1. | info only; cell only when not N/A |  | 6202-6219 (function 1806) |
| VDI-25 | NvidiaLicense | both | \\host\c$\Users\Public\Documents\NvidiaLogging\Log.NVDisplay.Container.exe.log (Check-NvidiaLicenseStatus), only for a licensable GPU product | SUCCESS: 'License renewed successfully', 'License acquired successfully', 'Platform detection successful'. ERROR: 'Failed to acquire license', 'Failed to renew license', 'Failed server communication', 'License has expired', 'No active license found for the client on license server', any other last line, empty log, or log file missing. NEUTRAL: NvidiaLogging folder absent, UNC failure, or GPU not licensable (N/A). | Uses the latest licence state event. Missing log is unknown. | 6220-6239 (function 1927) |
| VDI-26 | Spooler | both | Service Spooler: Get-Service via Invoke-Command, or Win32_Service by WMI if no WinRM | Running SUCCESS; otherwise ERROR if MarkSpoolerAsWarningOnly=0 (default), else WARNING | Failed query is unknown. | 6243-6346 |
| VDI-27 | CitrixPrint | both | Service cpsvc, same methods as Spooler | Running SUCCESS; otherwise ERROR if MarkSpoolerAsWarningOnly=0 (default), else WARNING | Failed query is unknown. | 6272-6288, 6321-6337 |
| VDI-28 | FSLogixEnabled | both | WinRM only: services frxsvc and frxccds; HKLM:\SOFTWARE\FSLogix\Profiles (Enabled, ProfileType, CCDLocations, VHDLocations, VolumeType), \ODFC (Enabled), \Logging (LogFile) | True (both services running and Profiles Enabled = 1) SUCCESS; otherwise False NORMAL, never a fault. Other registry values are logged only. | Enabled but service stopped is an error. | 6348-6373 (function 2600) |
| VDI-29 | UPMEnabled | both | WinRM only: service ctxProfile; HKLM:\SOFTWARE\Policies\Citrix\UserProfileManager (ServiceActive, PathToLogFile, PathToUserStore) | True (service running and ServiceActive = 1; a missing value or key is treated as 1) SUCCESS; otherwise False NORMAL, never a fault. Paths are logged only. | Reads both policy keys and the .ini setting; not configured is shown as such. | 6374-6391 |
| VDI-30 | WEMEnabled | both | WinRM only: services WemAgentSvc and WemLogonSvc; event log 'WEM Agent Service', message 'Agent successfully registered with configuration set*' in the last 30 minutes | True (both services running and registration event found) SUCCESS; otherwise False NORMAL, never a fault. Configuration set, cache sync mode and cache path are logged only. | Enabled but service stopped is an error. | 6392-6411 |
| VDI-31 | displaymode | both | wmic against root\citrix\hdx classes citrix_virtualchannel_thinwire, citrix_virtualchannel_graphics, citrix_virtualchannel_d3d; needs ShowGraphicsMode=1, WMI and a session user | info only. Default N/A, 'unknown' when a user is present. DeepCompressionEncoder = 'Pure H.264'; DeepCompressionV2Encoder = 'H.264 + Lossless'; CompatibilityEncoder = 'H.264 Compatibility Mode (ThinWire +)'; VideoCodecUse None = compatibility mode without selective H.264; 'For actively changing regions' = 'Selective H264'; graphics IsActive Active = 'Legacy Graphics'; Policy_AeroRedirection TRUE = 'DCR'. Later matches win. | Uses CIM, not wmic. | 6416-6490 |
| VDI-32 | EDT_MTU | both | ctxsession.exe /v run over WinRM, parsed by ConvertFrom-CtxSessionVerbose (TransportProtocols, EDT.Reliable.MTU) | info only; value shown when the transport is UDP*, TCP* means EDT is not in use |  | 6492-6530 (function 3049) |
| VDI-33 | CSEnabled | both | WinRM: service CSFalconService, Win32_SystemDriver CSAgent, AG value (AID) under HKLM:\SYSTEM\CrowdStrike\{9b03c1d9-3138-44ed-9fae-d9f4c034b88d}\{16e0423f-7058-48c9-a204-725362b67639}\Default (Get-CrowdStrikeServiceStatus) | SUCCESS True if both are running and AID is not empty, else WARNING False. Not installed = no cell. Needs ShowCrowdStrikeTests=1. The warning does not raise the machine's error count. | Stopped sensor is an error and stays visible in errors-only reports. | 6532-6568 (function 2853) |
| VDI-34 | CSVersion | both | DisplayVersion of 'CrowdStrike Windows Sensor' in the two HKLM Uninstall keys | info only; stored for syslog, not an HTML column |  | 6532-6568 |
| VDI-35 | CSCID | both | CU registry value under the CrowdStrike Default key | info only; stored for syslog, not an HTML column |  | 6532-6568 |
| VDI-36 | CSGroupTags | both | GroupingTags registry value under the CrowdStrike Default key | info only |  | 6532-6568 |
| VDI-37 | CSAID | both | AG registry value under the CrowdStrike Default key | info only (NORMAL); 'Missing' when empty, which makes CSEnabled a WARNING; not an HTML column |  | 6532-6568 |
| VDI-38 | Host connection possible | both | Test-WSMan and [WMI]\\host\root\cimv2 | Both fail: machine counted as error, host tests skipped, no separate cell |  | 6571-6575 |
| VDI-39 | RegState | both | Get-BrokerMachine RegistrationState | Registered SUCCESS; Initializing WARNING; any other value ERROR, or NEUTRAL when PowerState is Off |  | 6579-6599 |
| VDI-40 | MaintMode | both | Get-BrokerMachine InMaintenanceMode and MetadataMap (MaintenanceModeMessage); user from Get-LogLowLevelOperation over MaintenanceModeActionsFromPastinDays (30) | True WARNING ('ON, user, message'); else SUCCESS 'OFF' |  | 6601-6627 |
| VDI-41 | HostedOn | both | Get-BrokerMachine HostingServerName | info only |  | 6629-6632 |
| VDI-42 | VDAVersion | both | Get-BrokerMachine AgentVersion | Matches a SupportedVDAVersions wildcard (2203.*,2402.*,2507.*,2603.*) NEUTRAL, else WARNING. Unregistered, Off and blank version = NEUTRAL. |  | 6634-6665 |
| VDI-43 | AssociatedUserNames | both | Get-BrokerMachine AssociatedUserNames | info only |  | 6667-6670 |
| VDI-44 | Tags | both | Get-BrokerMachine Tags | info only |  | 6672-6675 |
| VDI-45 | MCSImageOutOfDate | both | Get-BrokerMachine ImageOutOfDate, only when ProvisioningType is MCS; column shown if ShowMCSColumns=1 | True ERROR; False SUCCESS; NEUTRAL in both cases when PowerState is Off |  | 6677-6715 |
| VDI-46 | LastConnectionTime | both | Get-BrokerMachine LastConnectionTime | Blank NEUTRAL 'NO DATA'; older than 90 days ERROR; older than 30 days WARNING; else SUCCESS |  | 6717-6743 |
| VDI-47 | SiteName | both | $sitename from the broker site (plus cloud site ID if AppendCCSiteIdToName) | info only; syslog only |  | 6745-6746 |
| VDI-48 | Nvidia GPU details (collected, not columns) | both | WMI root\CIMV2\NV | info only; a licensable product other than N/A triggers the NvidiaLicense check. No report column. |  | 1806-1926 |

## RDS: Multi-session machines

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| RDS-01 | Machine name | both | Get-BrokerMachine -Filter "SessionSupport -eq 'MultiSession'", DNSName | Blank DNSName: counted as error ('invalid computer object'); otherwise row key, info |  | 6852-6860 |
| RDS-02 | IPv4Address | both | [System.Net.Dns]::GetHostAddresses | NEUTRAL when resolved; lookup failure counted as warning, no cell |  | 6862-6879 |
| RDS-03 | CatalogName | both | Get-BrokerMachine CatalogName | info only |  | 6881-6884 |
| RDS-04 | DeliveryGroup | both | Get-BrokerMachine DesktopGroupName | Blank WARNING; else NEUTRAL |  | 6886-6896 |
| RDS-05 | PowerState | both | Get-BrokerMachine PowerState | On or Unmanaged SUCCESS; Off NEUTRAL; anything else, including Unknown, ERROR. Host tests run only for On, Unknown or Unmanaged. |  | 6898-6911 |
| RDS-06 | Ping | both | System.Net.NetworkInformation.Ping, 3 tries, 100 ms timeout, 1 s between tries (Test-Ping) | SUCCESS if answered; else NORMAL showing TIMEDOUT or FAILED, never a fault | No reply is unknown and other checks still run. A server that fails ping always stays in the report. | 6915-6922 (function 1398) |
| RDS-07 | WinRM | both | Test-WSMan -Authentication Default; OS version in ProductVersion must not be 0.0.0 | True SUCCESS; False WARNING |  | 6924-6933 (function 1436) |
| RDS-08 | WMI | both | [WMI]\\host\root\cimv2 in a background job, 20 s timeout | True SUCCESS; False WARNING |  | 6935-6944 (function 1461) |
| RDS-09 | UNC | both | Directory.Exists on \\host\C$, 1000 ms timeout | True SUCCESS; False WARNING |  | 6946-6955 (function 1496) |
| RDS-10 | Uptime | both | Win32_OperatingSystem.LastBootUpTime | ERROR if days > maxUpTimeDays*3 (default 21); WARNING if days > maxUpTimeDays (default 7); else SUCCESS; null counted as error |  | 6964-6991 |
| RDS-11 | AvgCPU | both | Average of Win32_Processor.LoadPercentage across sockets, one sample | &lt;75 SUCCESS; &lt;85 WARNING; &lt;95 ERROR; ==101 ERROR 'Err'; else ERROR (critical). Null result counted as error. | Average of 5 samples, 1 s apart. Failed query is unknown. | 6993-7005, 7030-7034 |
| RDS-12 | LogicalProcessors | both | Win32_Processor.NumberOfLogicalProcessors summed | >1 NEUTRAL; ==1 WARNING; otherwise no cell |  | 7007-7017 |
| RDS-13 | Sockets | both | Count of Win32_Processor instances | info only |  | 7018-7023 |
| RDS-14 | CoresPerSocket | both | Win32_Processor.NumberOfLogicalProcessors | info only | Uses physical cores, not logical processors. | 7024-7029 |
| RDS-15 | MemUsg | both | Win32_OperatingSystem TotalVisibleMemorySize and FreePhysicalMemory (CheckMemoryUsage) | &lt;75 SUCCESS; &lt;85 WARNING; &lt;95 ERROR; ==101 ERROR 'Err'; else ERROR (critical). A failed read is cast to 0 and shows SUCCESS (bug). | Failed query is unknown, never 0 % or green. | 7036-7052 (function 1645) |
| RDS-16 | TotalPhysicalMemoryinGB | both | Sum of Win32_PhysicalMemory.Capacity | >=4 NEUTRAL; >=2 WARNING; else ERROR |  | 7054-7069 |
| RDS-17 | CFreespace | both | Win32_LogicalDisk DeviceID='C:' DriveType=3 (CheckHardDiskUsage); drive list from diskLettersWorkers | Free %: >15 SUCCESS; ==0 ERROR 'Err'; &lt;5 ERROR; &lt;15 WARNING; exactly 15 falls through to ERROR. Null counted as error. | 15 % or more ok; 5 % to under 15 % warning; under 5 % error. Unreadable drive is unknown. Keyed by its own drive letter. | 7071-7094 (function 1704) |
| RDS-18 | DFreespace (and one column per further letter in diskLettersWorkers) | both | Win32_LogicalDisk for the letter, DriveType=3 | Free %: >15 SUCCESS; ==0 ERROR 'Err'; &lt;5 ERROR; &lt;15 WARNING; exactly 15 ERROR. Null counted as error. A 0% failure is written to CFreespace (bug). | 15 % or more ok; 5 % to under 15 % warning; under 5 % error. Unreadable drive is unknown. Keyed by its own drive letter. | 7071-7094 |
| RDS-19 | OSCaption | both | Win32_OperatingSystem.Caption | NEUTRAL when read, otherwise ERROR; null counted as error. A caption with Enterprise and multi-session switches off RDS licensing checks. |  | 7096-7119 |
| RDS-20 | OSBuild | both | Win32_OperatingSystem Version/BuildNumber | NEUTRAL when read, otherwise ERROR; null counted as error |  | 7096-7119 |
| RDS-21 | IsPVS | both | \\host\c$\Personality.ini containing 'WriteCacheType=' | SUCCESS when true; no fault state |  | 7121-7133 |
| RDS-22 | WriteCacheType | both | WriteCacheType in Personality.ini | 9 SUCCESS; 3 or 4 WARNING; 0, 1, 7, 8 or unknown ERROR; N/A NEUTRAL | 12 is judged as 9, 10 as 0 and 11 as 7 (the async forms). Any other unlisted value is unknown with its number. | 7135 |
| RDS-23 | PVSvDiskName | both | DiskName in Personality.ini | info only |  | 7136 |
| RDS-24 | IsMCS | both | 'ListOfDDCs=' in MCSPersonality.ini or Personality.ini | SUCCESS when true; no fault state |  | 7141 |
| RDS-25 | DiskMode | both | DiskMode in the personality file | info only |  | 7145 |
| RDS-26 | WCdrivefreespace | both | Win32_LogicalDisk for the write-cache drive with a recognised volume label (Get-WriteCacheDriveInfo) | >=15 SUCCESS; >=10 and &lt;15 WARNING; &lt;10 or 'Failed to connect' ERROR, or WARNING if FlagWCErrorAsWarning (default true); MCS plus 'Failed to connect' = NEUTRAL N/A | No write cache expected: not_applicable. Expected but the query failed: unknown. Expected, query succeeded and the drive or label is absent: error, or warning if FlagWCErrorAsWarning. "Expected" means PVS write cache type 4, 8 or 9 (or 12), or an MCS catalog with UseWriteBackCache on (CAT-12). | 7151-7172 |
| RDS-27 | vhdxSize_inGB | both | UNC file length of vdiskdif.vhdx (PVS) or mcsdif.vhdx (MCSIO) | % of maximum (PVS 40 GB, MCSIO 80 GB): &lt;50% SUCCESS; &lt;80% WARNING; >=80% ERROR, or WARNING if FlagWCErrorAsWarning (default true); N/A NEUTRAL; unreachable file counted as error |  | 7174-7216 |
| RDS-28 | NvidiaDriverVer | both | DCOM CIM, root\CIMV2\NV classes Gpu and System | info only |  | 7225-7242 |
| RDS-29 | NvidiaLicense | both | \\host\c$\Users\Public\Documents\NvidiaLogging\Log.NVDisplay.Container.exe.log | SUCCESS: renewed successfully, acquired successfully, Platform detection successful. ERROR: failed to acquire or renew, failed server communication, expired, no active license found, any other last line, empty or missing log file. NEUTRAL: logging folder absent, UNC failure, or not licensable. | Uses the latest licence state event. Missing log is unknown. | 7243-7262 |
| RDS-30 | RDSGracePeriodExpired | both | Event ID 1069 in Microsoft-Windows-TerminalServices-RemoteConnectionManager/Admin since LastBootUpTime, 30 s job timeout (Get-RDLicenseGracePeriodEventErrorsSinceBoot) | Found with count > 0 ERROR; else NEUTRAL (log missing, timeout and query failure also NEUTRAL). Enterprise multi-session: fixed N/A. |  | 7269-7280, 7342-7353 (function 2046) |
| RDS-31 | RDSGracePeriod | both | root\cimv2\terminalservices Win32_TerminalServiceSetting.GetGracePeriodDays (Get-RDSLicensingDetails) | >=10 days or exactly 0 SUCCESS (0 = licensed or never started); &lt;10 and >=5 WARNING; &lt;5 ERROR; unknown NEUTRAL. Forced to ERROR when RDSGracePeriodExpired is true. Enterprise multi-session: fixed N/A. | Compared as numbers: 10 or more ok, 5 to 9 warning, 1 to 4 error. 0 means no grace period is running: error if RDS-30 found it expired, or no licensing type (RDS-34) or licence server (RDS-35) is configured; unknown if those could not be read; otherwise ok. | 7281-7302 (function 2199) |
| RDS-32 | TerminalServerMode | both | Win32_TerminalServiceSetting.TerminalServerMode | AppServer SUCCESS; RemoteAdmin or anything else ERROR (only RemoteAdmin raises the error count). Enterprise multi-session: fixed AppServer, NORMAL. |  | 7303-7314 |
| RDS-33 | LicensingName | both | Win32_TerminalServiceSetting.LicensingName | Empty or 'Unknown' ERROR; else NEUTRAL. Enterprise multi-session: fixed 'AAD Per User'. |  | 7315-7323 |
| RDS-34 | LicensingType | both | Win32_TerminalServiceSetting.LicensingType | '5' or 'Unknown' ERROR; else NEUTRAL. Enterprise multi-session: fixed 6. | Not configured is a warning. | 7324-7332 |
| RDS-35 | LicenseServerList | both | Win32_TerminalServiceSetting.GetSpecifiedLicenseServerList | 'Unknown' ERROR; else NEUTRAL. Enterprise multi-session: fixed N/A. |  | 7333-7341 |
| RDS-36 | Spooler | both | Service Spooler by WinRM Get-Service or WMI Win32_Service | Running SUCCESS; otherwise ERROR if MarkSpoolerAsWarningOnly=0 (default), else WARNING | Failed query is unknown. | 7357-7384, 7413-7433 |
| RDS-37 | CitrixPrint | both | Service cpsvc by WinRM Get-Service or WMI Win32_Service | Running SUCCESS; otherwise ERROR if MarkSpoolerAsWarningOnly=0 (default), else WARNING | Failed query is unknown. | 7386-7402, 7435-7451 |
| RDS-38 | FSLogixEnabled | both | WinRM: services frxsvc and frxccds; HKLM:\SOFTWARE\FSLogix\Profiles, \ODFC, \Logging | Both services running and Enabled = 1: SUCCESS True; else NORMAL False, never a fault | Enabled but service stopped is an error. | 7462-7487 |
| RDS-39 | UPMEnabled | both | WinRM: service ctxProfile; HKLM:\SOFTWARE\Policies\Citrix\UserProfileManager ServiceActive | Running and ServiceActive = 1 (missing treated as 1): SUCCESS True; else NORMAL False, never a fault | Reads both policy keys and the .ini setting; not configured is shown as such. | 7488-7505 |
| RDS-40 | WEMEnabled | both | WinRM: services WemAgentSvc and WemLogonSvc; 'WEM Agent Service' event log, last 30 minutes | Running and registered: SUCCESS True; else NORMAL False, never a fault | Enabled but service stopped is an error. | 7506-7525 |
| RDS-41 | CSVersion | both | Uninstall registry keys, 'CrowdStrike Windows Sensor' | info only; not an HTML column |  | 7538 |
| RDS-42 | CSCID | both | CrowdStrike Default registry key, CU value | info only; not an HTML column |  | 7540 |
| RDS-43 | CSGroupTags | both | CrowdStrike Default registry key, GroupingTags value | info only |  | 7542 |
| RDS-44 | CSEnabled | both | Service CSFalconService, driver CSAgent, AG registry value | Both running and AID not empty SUCCESS; else WARNING; not installed = no cell | Stopped sensor is an error and stays visible in errors-only reports. | 7544-7557 |
| RDS-45 | CSAID | both | CrowdStrike Default registry key, AG value | info only; 'Missing' when empty; not an HTML column |  | 7547-7552 |
| RDS-46 | Host connection possible | both | Test-WSMan and WMI connection results | Both fail: machine counted as error, host tests skipped, no separate cell |  | 7569-7573 |
| RDS-47 | Serverload | both | Get-BrokerMachine LoadIndex | >= loadIndexError (8500) ERROR; >= loadIndexWarning (6000) WARNING; else SUCCESS | Missing load index is unknown. | 7577-7582 |
| RDS-48 | RegState | both | Get-BrokerMachine RegistrationState | Registered SUCCESS; Initializing WARNING; other ERROR, or NEUTRAL when PowerState is Off |  | 7584-7604 |
| RDS-49 | MaintMode | both | Get-BrokerMachine InMaintenanceMode, MetadataMap; Get-LogLowLevelOperation | True WARNING ('ON, user, message'); else SUCCESS 'OFF' |  | 7606-7632 |
| RDS-50 | VDAVersion | both | Get-BrokerMachine AgentVersion | Matches SupportedVDAVersions (2203.*,2402.*,2507.*,2603.*) NEUTRAL, else WARNING; Unregistered, Off and blank = NEUTRAL |  | 7634-7665 |
| RDS-51 | HostedOn | both | Get-BrokerMachine HostingServerName | info only; 'Not Known' when blank |  | 7672-7681 |
| RDS-52 | Tags | both | Get-BrokerMachine Tags | info only |  | 7683-7686 |
| RDS-53 | MCSImageOutOfDate | both | Get-BrokerMachine ImageOutOfDate, ProvisioningType MCS only | True ERROR; False SUCCESS; NEUTRAL when PowerState is Off |  | 7688-7726 |
| RDS-54 | ConnectedUsers | both | Get-BrokerMachine AssociatedUserNames; column shown if ShowConnectedXenAppUsers=1 | info only |  | 7728-7750 |
| RDS-55 | ActiveSessions | both | Get-BrokerMachine SessionCount against the AssociatedUserNames count | SessionCount > connected user count ERROR; else NEUTRAL |  | 7752-7762 |
| RDS-56 | LastConnectionTime | both | Get-BrokerMachine LastConnectionTime | Blank NEUTRAL 'NO DATA'; older than 90 days ERROR; older than 30 days WARNING; else SUCCESS |  | 7764-7790 |
| RDS-57 | SiteName | both | $sitename | info only; syslog only |  | 7792-7793 |
| RDS-58 | Nvidia GPU details (collected, not columns) | both | WMI root\CIMV2\NV | info only; a licensable product other than N/A triggers the NvidiaLicense check. No report column. |  | 1806-1926 |

## STK: Stuck sessions

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| STK-01 | Connected with no user during logon | both | Get-BrokerSession: SessionState, UserName, LogonInProgress, SessionStateChangeTime | Listed if SessionState Connected, UserName null, LogonInProgress true and state change more than 10 minutes ago ('0:10') |  | 7881-7886 |
| STK-02 | Stuck in PreLogon | both | Get-BrokerSession AppState, SessionStateChangeTime | Listed if AppState PreLogon for more than 10 minutes |  | 7888-7893 |
| STK-03 | Not active too long | both | Get-BrokerSession SessionState, SessionStateChangeTime | Listed if SessionState is not Active and state change is older than MaxDisconnectTimeInHours (8) |  | 7895-7900 |
| STK-04 | Unbrokered too long | both | Get-BrokerSession ConnectionMode, SessionStateChangeTime | Listed if ConnectionMode Unbrokered and state change is older than MaxDisconnectTimeInHours (8) |  | 7910-7915 |
| STK-05 | Brokered long ago with no state change | both | Get-BrokerSession BrokeringTime, BrokeringDuration, SessionStateChangeTime | Listed if BrokeringTime is set, BrokeringDuration > 0, and BrokeringTime and SessionStateChangeTime are both older than MaxDisconnectTimeInHours (8) | Active sessions are listed as long-running (info), not stuck. | 7933-7938 |
| STK-06 | Brokered and established long ago | both | Get-BrokerSession BrokeringTime, BrokeringDuration, EstablishmentDuration | Listed if BrokeringTime is set, BrokeringDuration > 0, EstablishmentDuration > 0 and BrokeringTime is older than MaxDisconnectTimeInHours (8) | Active sessions are listed as long-running (info), not stuck. | 7940-7945 |
| STK-07 | Machine name | both | Get-BrokerSession DNSName/MachineName | info only | One row per session (session UID), not per machine. | 7987-7989 |
| STK-08 | CatalogName | both | Get-BrokerSession CatalogName | info only |  | 7991-7994 |
| STK-09 | DesktopGroupName | both | Get-BrokerSession DesktopGroupName | info only |  | 7996-7999 |
| STK-10 | UserName | both | Get-BrokerSession UserName, then BrokeringUserName | UserName present NEUTRAL; only BrokeringUserName WARNING; neither ERROR |  | 8001-8013 |
| STK-11 | SessionState | both | Get-BrokerSession SessionState | Connected WARNING; else SUCCESS |  | 8015-8020 |
| STK-12 | AppState | both | Get-BrokerSession AppState | PreLogon WARNING; else SUCCESS |  | 8022-8027 |
| STK-13 | SessionStateChangeTime | both | Get-BrokerSession SessionStateChangeTime, BrokeringTime | ERROR if Disconnected and older than MaxDisconnectTimeInHours (8); or BrokeringTime and state change both older than 8 h; or PreLogon/Connected and older than 10 minutes. Else SUCCESS. |  | 8029-8039 |
| STK-14 | LogonInProgress | both | Get-BrokerSession LogonInProgress | True ERROR; else SUCCESS |  | 8041-8046 |
| STK-15 | LogoffInProgress | both | Get-BrokerSession LogoffInProgress | True ERROR; else SUCCESS |  | 8048-8053 |
| STK-16 | ClientAddress | both | Get-BrokerSession ClientAddress | 127.0.0.1 WARNING; else SUCCESS |  | 8055-8060 |
| STK-17 | ConnectionMode | both | Get-BrokerSession ConnectionMode | Unbrokered WARNING; else SUCCESS |  | 8062-8067 |
| STK-18 | Protocol | both | Get-BrokerSession Protocol | Console ERROR; RDP WARNING; else SUCCESS |  | 8069-8076 |
| STK-19 | SiteName | both | $sitename | info only; syslog only |  | 8080-8081 |

## ICA: Session protocol details

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| ICA-01 | SessionId | both | ctxsession.exe verbose output, ConvertFrom-CtxSessionVerbose | info only (parser; used by later VDA code) |  | 3049-3184 |
| ICA-02 | Connection | both | ctxsession.exe verbose output: TransportProtocols, LocalAddress, RemoteAddress, ClientAddress | info only |  | 3049-3184 |
| ICA-03 | Security | both | ctxsession.exe verbose output: SecurityProtocol, SecurityCipher, CipherStrength, ICAEncryption | info only |  | 3049-3184 |
| ICA-04 | ICAStatistics | both | ctxsession.exe verbose output | info only |  | 3049-3184 |
| ICA-05 | EDT statistics | both | ctxsession.exe verbose output | info only |  | 3049-3184 |
| ICA-06 | RendezvousVersion | both | ctxsession.exe verbose output | info only |  | 3049-3184 |
| ICA-07 | HDXDirectState | both | ctxsession.exe verbose output | info only |  | 3049-3184 |
| ICA-08 | ReducerVersion | both | ctxsession.exe verbose output | info only |  | 3049-3184 |

## PVF: PVS farm

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| PVF-01 | Farm | pvs | Get-PVSFarm .FarmName (Citrix.PVS.SnapIn) | info only |  | BOTH scripts. 1909: 336-344, 827; 77: 333-341 |
| PVF-02 | DBServerName | pvs | Get-PVSFarm .DatabaseServerName | info only (NEUTRAL) |  | BOTH scripts. 1909: 346-347; 77: 343-344 |
| PVF-03 | DatabaseName | pvs | Get-PVSFarm .DatabaseName | info only (NEUTRAL) |  | BOTH scripts. 1909: 349-350; 77: 346-347 |
| PVF-04 | OfflineDB | pvs | Get-PVSFarm .OfflineDatabaseSupportEnabled | info only (NEUTRAL) |  | BOTH scripts. 1909: 352-353; 77: 349-350 |
| PVF-05 | LicenseServer | pvs | Get-PVSFarm .LicenseServer | info only (NEUTRAL) |  | BOTH scripts. 1909: 355-356; 77: 352-353 |

## PVS: PVS servers

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| PVS-01 | PVS Server (name) | pvs | Get-PvsServer .ServerName | info only |  | BOTH scripts. 1909: 367-374; 77: 364-371 |
| PVS-02 | Ping | pvs | System.Net.NetworkInformation.Ping.Send(host, 100 ms); an exception returns "Failure" | good: result = "Success" (case-insensitive); error: any other status, shown as text. All other server checks and the write of the result row sit inside the success branch, so a server that fails ping is missing from the report. | No reply is unknown and other checks still run. A server that fails ping always stays in the report. | BOTH scripts. 1909: 174-182, 377-380, 470-474; 77: 171-179, 374-377, 467-471 |
| PVS-03 | SoapService | pvs | Get-Service -Name "soapserver" -ComputerName &lt;server> | good: Status matches "Running"; error: anything else, including service missing or query failure | Stopped automatic service is an error and is named. Failed query is unknown. | BOTH scripts. 1909: 384-390; 77: 381-387 |
| PVS-04 | StreamService | pvs | Get-Service -Name "StreamService" -ComputerName &lt;server> | good: Status matches "Running"; error: anything else, including service missing or query failure | Stopped automatic service is an error and is named. Failed query is unknown. | BOTH scripts. 1909: 392-398; 77: 389-395 |
| PVS-05 | TFTPService | pvs | Get-Service -Name "BNTFTP" -ComputerName &lt;server> | good: Status matches "Running"; error: anything else, including service missing or query failure | Stopped automatic service is an error and is named. Failed query is unknown. | BOTH scripts. 1909: 400-407; 77: 397-404 |
| PVS-06 | AvgCPU | pvs | Get-Counter -ComputerName &lt;server> "\Processor(_Total)\% Processor Time" -SampleInterval 1 -MaxSamples 5, averaged, 1 decimal | Value is rounded to [int] first. good: &lt; 75; warning: &lt; 85; error ("high"): &lt; 95; error shown as "Err": = 101 (sentinel for failed query); error ("critical"): everything else (>= 95) | Average of 5 samples, 1 s apart. Failed query is unknown. | BOTH scripts. 1909: 185-191, 414-423; 77: 182-188, 411-420 |
| PVS-07 | MemUsg | pvs | WMI Win32_OperatingSystem: (TotalVisibleMemorySize - FreePhysicalMemory) / TotalVisibleMemorySize | good: &lt; 0.75; warning: &lt; 0.85; error ("high"): &lt; 0.95; error "Err": = 1.01 (intended failure sentinel); error ("critical"): everything else (>= 0.95). Actual behaviour on query failure: result is null and shows good with text " ]". | Failed query is unknown, never 0 % or green. | BOTH scripts. 1909: 194-205, 426-432; 77: 191-202, 423-429 |
| PVS-08 | &lt;drive>Freespace (one column per drive letter: CFreespace, DFreespace, FFreespace by default) | pvs | WMI Win32_LogicalDisk filter DeviceID='&lt;letter>:' (Size, FreeSpace); letters from setting diskLetters | Percent is rounded to [int]. As coded, in this order: good: > 15; warning: &lt; 15; error: &lt; 5 (never reached); error "Err": = 0 (never reached); error: everything else, which is only exactly 15 after rounding. Evident intent: good > 15, warning 5 to 15, error &lt; 5, error "Err" when the query fails. | 15 % or more ok; 5 % to under 15 % warning; under 5 % error. Unreadable drive is unknown. Keyed by its own drive letter. | BOTH scripts. 1909: 133-137, 434-450; 77: 130-134, 431-447 |
| PVS-09 | Active | pvs | Get-PvsServerStatus -ServerName &lt;server> .Status | good: Status = 1 ("active"); error: anything else ("inactive") |  | BOTH scripts. 1909: 455-460; 77: 452-457 |
| PVS-10 | deviceCount | pvs | Get-PvsServerStatus -ServerName &lt;server> .DeviceCount | good: >= 1 ("N active"); warning: otherwise ("No devices on this server"); no error state |  | BOTH scripts. 1909: 464-468; 77: 461-465 |

## PVD: PVS vDisks

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| PVD-01 | vDiskName | pvs | Get-PvsDiskInfo -SiteName $siteName .Name | info only | Keyed by site, store and name. | BOTH scripts. 1909: 482-492, 621-623; 77: 479-489, 617-619 |
| PVD-02 | Site | pvs | Get-PvsDiskInfo .SiteName | info only (NEUTRAL) |  | BOTH scripts. 1909: 494-497; 77: 491-494 |
| PVD-03 | Store | pvs | Get-PvsDiskInfo .StoreName | info only (NEUTRAL) |  | BOTH scripts. 1909: 499-502; 77: 496-499 |
| PVD-04 | vDiskFileName | pvs | Get-PvsDiskVersion -Name -SiteName -StoreName .DiskFileName | info only (Neutral) |  | BOTH scripts. 1909: 508-516, 551; 77: 504-512, 547 |
| PVD-05 | deviceCount (per version) | pvs | Get-PvsDiskVersion .DeviceCount | info only (Neutral) |  | BOTH scripts. 1909: 518-522, 552; 77: 514-518, 548 |
| PVD-06 | CreateDate (per version) | pvs | Get-PvsDiskVersion .CreateDate | info only (Neutral) |  | BOTH scripts. 1909: 524-527, 553; 77: 520-523, 549 |
| PVD-07 | ReplState (per version) | pvs | Get-PvsDiskVersion .GoodInventoryStatus | Per version: good if GoodInventoryStatus -like "True", otherwise error. The cell colour comes only from the last version returned by the cmdlet, because the error counter is reset for each version; bad earlier versions do not turn it red. | Every version is checked; the worst state wins. | BOTH scripts. 1909: 529-548, 554; 77: 525-544, 550 |
| PVD-08 | WriteCacheType | pvs | Get-PvsDiskInfo .WriteCacheType | good: 9 (device RAM with overflow to disk) or 4 (device hard disk); warning: 3 (device RAM); error: 0 (private mode R/W), 8 (device hard disk persistent), 1 (PVS server disk), 7 (PVS server disk persistent). Any other value leaves the cell blank and neutral. Script comment says the desired states may be changed. | 12 is judged as 9, 10 as 0 and 11 as 7 (the async forms). Any other unlisted value is unknown with its number. | BOTH scripts. 1909: 556-593; 77: 552-589 |
| PVD-09 | LoadBalancingAlgorithm | pvs | Get-PvsDiskInfo .SubnetAffinity, read only when .ServerName is empty | When ServerName = "": good: SubnetAffinity 1 (Best Effort) or 0 (None, least busy server); warning: 2 (Fixed); any other value blank. When ServerName is not empty the next check overrides this one. | Unlisted value is shown as unknown with its number. | BOTH scripts. 1909: 596-616; 77: 592-612 |
| PVD-10 | Fixed server assignment (shown in the LoadBalancingAlgorithm column) | pvs | Get-PvsDiskInfo .ServerName | error: ServerName is not equal to "" ("No LoadBalancing! Server is fix assigned to &lt;server>"). A null value also counts as not equal to "". |  | BOTH scripts. 1909: 596-600, 618-619; 77: 592-596, 614-615 |

## PVT: PVS target devices

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| PVT-01 | TargetDeviceName | pvs | Get-PvsDevice .Name, filtered on .CollectionName by setting Collections ("every" = all) | info only |  | BOTH scripts. 1909: 635-650, 725; 77: 631-646, 837 |
| PVT-02 | CollectionName | pvs | Get-PvsDevice .CollectionName | info only (NEUTRAL) |  | BOTH scripts. 1909: 642, 652-655; 77: 638, 648-651 |
| PVT-03 | Ping | pvs | System.Net.NetworkInformation.Ping.Send(host, 100 ms) | good: "Success"; error: any other status. Unlike the server check, the other checks still run after a failed ping. | No reply is unknown and other checks still run. A server that fails ping always stays in the report. | BOTH scripts. 1909: 698-702; 77: 670-674 |
| PVT-04 | Retry (with colour thresholds) | pvs | Get-PvsDeviceStatus -Name &lt;target> .Status | Value cast to [int]. neutral (never green): &lt;= 100; warning: &lt;= 1000; error: > 1000. Thresholds are hard-coded; the setting retrythresholdWarning (15) is not used. | Retries are the number before the comma; a number after it is RAM cache percent used, shown separately. Empty means the device is not active: not_applicable. | 1909 script ONLY (added in V1.4.1): 679-694 |
| PVT-05 | Retry (info only) | pvs | Get-PvsDeviceStatus -Name &lt;target> .Status | info only (NEUTRAL). The footer prints "Retry Threshold = 15" but no comparison is made. |  | 77 script ONLY (this variant): 664-668 |
| PVT-06 | vDisk_PVS (from the target's WMI provider) | pvs | WMI namespace root/Citrix/PVS, class PVS_VDisk .VDisk_Name on the target | info only (NEUTRAL). Overwrites the DiskFileName value set just before it, even when the WMI query returns nothing. |  | 1909 script ONLY: 711-716 |
| PVT-07 | vDisk_PVS (disk file name from PVS) | pvs | Get-PvsDeviceStatus -Name &lt;target> .DiskFileName | info only (NEUTRAL) |  | Reported by the 77 script ONLY: 676-678. The 1909 script also reads it (706-708) and logs it, but then overwrites it. |
| PVT-08 | vDisk_Version | pvs | Get-PvsDeviceInfo -Name &lt;target> .DiskVersion | info only (NEUTRAL) |  | BOTH scripts. 1909: 657-662; 77: 653-658 |
| PVT-09 | PVSServer | pvs | Get-PvsDeviceInfo -Name &lt;target> .ServerName | info only (NEUTRAL) |  | BOTH scripts. 1909: 664-666; 77: 660-662 |
| PVT-10 | BootTime | pvs | WMI namespace root/Citrix/PVS, class PVS_Target .Boot_Time_In_Sec on the target | info only (NEUTRAL), shown as "N sec" |  | 1909 script ONLY: 668-672 |
| PVT-11 | PVSClientVersion | pvs | WMI namespace root/Citrix/PVS, class PVS_Target .Target_Software_Version on the target | info only (NEUTRAL) |  | 1909 script ONLY: 674-676 |
| PVT-12 | WriteCache (volume size) | pvs | WMI namespace root/Citrix/PVS, class PVS_VDisk .Write_Cache_Volume_Size on the target | info only (NEUTRAL), shown as "N MB"; no usage threshold | Sizes are compared as numbers in bytes; missing file is unknown. | 1909 script ONLY: 711, 718-720 |
| PVT-13 | WriteCache: Personality.ini readable | pvs | Test-Path \\&lt;target>\c$\Personality.ini (SMB) | Not readable: neutral, text "Cache not readable". Readable: continue with the type-specific checks. | Sizes are compared as numbers in bytes; missing file is unknown. | 77 script ONLY: 686-693, 829-832 |
| PVT-14 | WriteCache: type in use on the target | pvs | Line containing "WriteCacheType" in \\&lt;target>\c$\Personality.ini; must equal exactly '$WriteCacheType=4', '=9' or '=3' | 4, 9 and 3 go to their own checks; warning: any other value ("Other WriteCache Type"). Type 3 is neutral. | Sizes are compared as numbers in bytes; missing file is unknown. | 77 script ONLY: 690-699, 748, 813, 822-826 |
| PVT-15 | WriteCache: cache file size, type 4 (device hard disk) | pvs | \\&lt;target>\d$\.vdiskcache file length (SMB); maximum $PvsWriteMaxSize = 10gb hard-coded | Intended: good: &lt; 10gb * 0.5 (5 GB); warning: &lt; 10gb * 0.8 (8 GB); error: otherwise. As coded it compares text with a number, so results are wrong. File missing: cell left blank. | Sizes are compared as numbers in bytes; missing file is unknown. | 77 script ONLY: 699-736 |
| PVT-16 | WriteCache: overflow file size, type 9 (RAM with overflow to disk) | pvs | \\&lt;target>\d$\vdiskdif.vhdx file length (SMB); maximum $PvsWriteMaxSize = 10gb hard-coded | Intended: good: &lt; 10gb * 0.5 (5 GB); warning: &lt; 10gb * 0.8 (8 GB); error: otherwise. Same text comparison bug as type 4. File missing: shows good, with an empty size or the size left over from an earlier target. | Sizes are compared as numbers in bytes; missing file is unknown. | 77 script ONLY: 748-791, 802-808 |
| PVT-17 | WriteCache: RAM cache use, type 9 | pvs | WMI Win32_PerfFormattedData_PerfOS_Memory .PoolNonPagedBytes on the target, / 1MB, truncated | info only; the cell colour comes from the overflow file size. Text "&lt;size> GB, &lt;N> MB on Ram" | Sizes are compared as numbers in bytes; missing file is unknown. | 77 script ONLY: 751-753, 802-808 |
| PVT-18 | WriteCache: RAM cache use, type 3 (device RAM) | pvs | WMI Win32_PerfFormattedData_PerfOS_Memory .PoolNonPagedBytes on the target, / 1MB, truncated | info only (Neutral), text "N MB on Ram" | Sizes are compared as numbers in bytes; missing file is unknown. | 77 script ONLY: 813-821 |
| PVT-19 | vDisk default image match (collected, never shown) | pvs | Line matching "Diskname" in \\&lt;target>\c$\Personality.ini, text from character 12, matched against $DefaultVDISK | SUCCESS whether or not it matches; a mismatch only logs an error "vDisk unknown". $DefaultVDISK is not defined in the script or XML, so it always matches. The "vDisk" result has no report column. Runs only for types 4 and 9. | Reported when a default image is configured. | 77 script ONLY: 738-745, 793-800 |
| PVT-20 | Configured write cache type of the assigned vDisk (collected, never used) | pvs | Get-PvsDeviceInfo .DiskLocatorId, then Get-PvsDiskInfo -DiskLocatorId .WriteCacheType | No verdict and not reported; the only comparison that used it is commented out. |  | 77 script ONLY: 682-687 |
| PVT-21 | Collection filter | pvs | XML Collections compared with the target's CollectionName | info only (scope filter). A target is included when its CollectionName is in the list, or always when the list contains 'every'. |  | 1909+ script ~638-645; 7.7-1906 script ~634-641 |

## OUT: Report and output features

| ID | Check | Where | Source | Original rule | App rule | Lines |
|---|---|---|---|---|---|---|
| OUT-01 | Infrastructure Health Score | both | Computed by Get-InfrastructureHealthScore over controller, Cloud Connector, StoreFront, licence, catalog, delivery group, tag, connection failure, hypervisor, VDI, multi-session and stuck-session results | Rounded 100 - (ERROR cells / (SUCCESS+WARNING+ERROR cells) x 100); 100 if no judged cells; NEUTRAL cells ignored and WARNING cells do not lower it. No colour verdict. Below 100 triggers the email when MailOnlyOnFridayAndError is "yes" | Rounded down; shown with coverage; "Not available" when nothing could be judged. | 3524-3552 (called near 8268-8278) |
| OUT-02 | Script runtime | both | Script start and end time | info only; log only |  | 8282-8286 |
| OUT-03 | PVS snap-in available | pvs | Get-PSSnapin / Add-PSSnapin Citrix.PVS.SnapIn | Load failure: error "Error loading Citrix.PVS.SnapIn PowerShell snapin" and the script stops with no report. |  | BOTH scripts. 1909: 48-51; 77: 45-48 |
| OUT-04 | Exclusions by catalog, delivery group and tag | both | XML ExcludedCatalogs, ExcludedDeliveryGroups, ExcludedTags; wildcard -Like or exact match on full name, short name or published name; -IgnoreExclusions switch turns it off | info only (scope filter) |  | 4925-4950 (catalog), ~5205-5240 (delivery group), 5517-5575 (tag), ~5855-5862 (VDI), ~6835-6842 (XenApp), ~5610 (connection failures), ~7947-7981 (stuck sessions) |
| OUT-05 | Errors-only row filter | both | XML ShowOnlyErrorVDI, ShowOnlyErrorXA; switches -ErrorsOnly and -FullReport; counters $ErrorVDI and $ErrorXA | When on, a row is written only if the machine's counter is > 0. The counter also rises on WARNING cells, but not on CrowdStrike warnings or failures. -ErrorsOnly forces on, -FullReport forces off; both or neither means the XML value applies. |  | 293-301, 6748-6755, 7795-7802 |
| OUT-06 | Title with site name and version | both | XML EnvironmentName; site name and controller version | info only. Format: '&lt;EnvironmentName> for Site &lt;sitename> v&lt;major.minor>' |  | 8110-8118 |
| OUT-07 | Footer block | both | Site properties and XML: health score, uptime threshold, maximum disconnect time, ConnectionLeasingEnabled, LocalHostCacheEnabled; on-prem also database, licence server name, port, edition, model and grace period | info only |  | 3473-3520 |
| OUT-08 | RFC 5424 syslog per entity | both | Syslog functions; XML CheckOutputSyslog, OutputSyslog, PrivateEnterpriseNumber, SyslogFileOnly, SyslogServer | Severity is Error if any error flag was set, else Warning if any warning flag was set, else Informational. Always written to file; sent over UDP 514 only when SyslogFileOnly=false. HTTP/HTTPS transport exists in the function but is unused. | Written by the app from stored results; correct escaping. | 1082-1397, plus a block after each entity (e.g. 5155-5185, 6757-6787, 8080-8104) |
| OUT-09 | E-mail report | both | SMTP; XML CheckSendMail, MailOnlyOnFridayAndError, emailFrom, emailTo, emailCC, smtp* | Sent when CheckSendMail=1. If MailOnlyOnFridayAndError='yes', sent only when the health score is &lt; 100 or the day is Friday. | TLS required unless explicitly turned off; password stored by the runner. | 8288-8335 |
| OUT-10 | Multi-site run | both | Switches -All, -UseRunspace, -ParamsFile; runspace pool or jobs | info only. Thread limit is logical CPUs minus 1 (4 if one CPU or fewer). |  | 119-226, 8337-8420 |
| OUT-11 | Retry Threshold footer | pvs | XML retrythresholdWarning | info only. The value is printed but is not used for any verdict. |  | 1909+ script ~311-332 (line 324); 7.7-1906 script line 321 |

## PRO: User profile checks

PRO, NET, LOG and HST apply to both on-premises and cloud sites.

| ID | Check | Measures | App rule |
|---|---|---|---|
| PRO-01 | Profile engine | FSLogix, Citrix Profile Management, both or unknown, from folder evidence | Info; unknown when no evidence. Also one estate result (All FSLogix, All Citrix CPM, Mixed / Hybrid, Undetected) from folder evidence and host signals, with source Storage-Only or Storage+Host |
| PRO-02 | Host profile engine | Registry and service state on sampled session hosts | Warning when CPM and FSLogix Profiles are both enabled on one host. CPM with FSLogix Office containers (ODFC) only is info "Hybrid". Warning when CPM is active on a sampled host but the site has no CPM share |
| PRO-03 | Profile size | Total size per user and per container | Over 15 GB warning (configurable) |
| PRO-04 | Days since last write | Age of the newest container or profile file | 90 days or more: info "possibly stale"; never a deletion instruction |
| PRO-05 | Largest known folder | Largest of the known cache folders inside a CPM profile | Info |
| PRO-06 | Folder breakdown | Largest folders inside one selected profile | Info |
| PRO-07 | Unreadable folders | Folders the account could not read | Unknown and "Incomplete" |
| PRO-08 | Broker match | Delivery group and last session for the user | Info; matched, not found or unavailable |
| PRO-09 | Cache growth | Browser and Teams caches in the profile | Warning at 2 GB or more (configurable; app default) |
| PRO-10 | Size change | Growth since the previous scan | Info |
| PRO-11 | CPM VHDX containers | Full profile, OneDrive and mirrored-folder containers | Counted in the profile, not as FSLogix |
| PRO-12 | Duplicate engines for one user | Same user in FSLogix and CPM stores | Warning when the user has an FSLogix profile container and a CPM profile. An Office container beside a CPM profile is info |

## NET: Network checks

| ID | Check | Measures | App rule |
|---|---|---|---|
| NET-01 | ICA round trip | IcaRttMS per session | 150 ms or more is slow |
| NET-02 | Network latency | IcaLatency per session, one way | Twice the value: 80 ms or more points to network; below 30 ms points to host. 0, or 64000 and above, is not a usable reading: unknown, and left out of percentiles |
| NET-03 | Slow-session cause | Network, host, mixed or unknown | Computed from the two values above |
| NET-04 | Latency by client subnet | P50 and P95 per /24 | Info; worst ten listed |
| NET-05 | Latency by machine and delivery group | P50 and P95 | Info; worst ten listed |
| NET-06 | Probe connect time | TCP connect time from the app server or a chosen Windows PC | Info; trend |
| NET-07 | Probe failures | Failed TCP connects as a percentage | Any failure warning; all failed error |
| NET-08 | Failed connections | Connection failures by reason over time | Info; trend |
| NET-09 | Coverage | Successful collections against expected | Below 80 % no verdict is given |
| NET-10 | NetScaler WAN and data centre latency | HDX Insight values | Manual step in the guidance page; not collected |

## LOG: Logon checks

| ID | Check | Measures | App rule |
|---|---|---|---|
| LOG-01 | Logon duration | LogOnDuration per session | P50, P95, P99; over 30 s counted as slow |
| LOG-02 | Brokering | BrokeringDuration | P95 |
| LOG-03 | VM start | VMStart start and end | P95 |
| LOG-04 | HDX connection | HdxStart start and end | P95 |
| LOG-05 | Group policy | GpoStart start and end | P95 |
| LOG-06 | Profile load | ProfileLoadStart start and end | P95 |
| LOG-07 | Logon scripts | LogOnScriptsStart start and end | P95 |
| LOG-08 | Interactive session | InteractiveStart start and end | P95 |
| LOG-09 | Slowest phase | Phase with the highest P95 | Null phases are unknown, never fastest |
| LOG-10 | Shift windows | 06:30-07:30 and 18:30-19:30 site time | Shown separately |
| LOG-11 | Slowest users | Ten slowest by P95 | Info |

## HST: Session host samples

| ID | Check | Measures | App rule |
|---|---|---|---|
| HST-01 | Disk read and write latency | Average seconds per read and per write | Above 15 ms error |
| HST-02 | Security agent CPU | CPU of the configured agent processes, divided by logical processors | Info; trend |
| HST-03 | Imprivata process use | CPU and memory of configured processes | Info; trend |
| HST-04 | Browser process use | Count, CPU and memory | Info; trend |
| HST-05 | Epic Hyperdrive process use | Count, CPU and memory | Info; trend |
| HST-06 | Host CPU | Total processor use | Info; trend |
| HST-07 | Host memory | Memory in use | Info; trend |
| HST-08 | Disk queue length | Average queue length | Info; trend |

$ErrorActionPreference = "SilentlyContinue"

Write-Output "=== RELATED PROCESSES ==="
Get-Process |
    Where-Object { $_.ProcessName -match "lm|bionic|llm|ollama|node|powershell" } |
    Select-Object Id, ProcessName, StartTime, MainWindowTitle, Path |
    Format-Table -AutoSize

Write-Output "=== SMBUSER STARTUP FOLDER ==="
Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup" -Force |
    Select-Object Name, FullName

Write-Output "=== MACHINE STARTUP FOLDER ==="
Get-ChildItem "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\StartUp" -Force |
    Select-Object Name, FullName

Write-Output "=== ACCESSIBLE RUN KEYS ==="
Get-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Run,
    HKLM:\Software\Microsoft\Windows\CurrentVersion\Run |
    Format-List

Write-Output "=== RELEVANT SCHEDULED TASKS ==="
Get-ScheduledTask |
    Where-Object {
        $_.TaskName -match "lm|bionic|llm|ollama|ai" -or
        ($_.Actions | Out-String) -match "lm|bionic|llm|ollama|powershell"
    } |
    Select-Object TaskName, TaskPath, State, Actions

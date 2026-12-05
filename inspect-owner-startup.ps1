$ErrorActionPreference = "SilentlyContinue"
$startup = "C:\Users\Owner\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup"

Write-Output "=== OWNER STARTUP ==="
Get-ChildItem $startup -Force |
    Select-Object Name, FullName, Extension, Length |
    Format-Table -AutoSize

Write-Output "=== SCRIPT CONTENT ==="
Get-ChildItem $startup -Include *.ps1, *.bat, *.cmd, *.vbs -File -Recurse |
    ForEach-Object {
        Write-Output ("--- " + $_.FullName)
        Get-Content $_.FullName
    }

Write-Output "=== SHORTCUT TARGETS ==="
$shell = New-Object -ComObject WScript.Shell
Get-ChildItem $startup -Filter *.lnk |
    ForEach-Object {
        $shortcut = $shell.CreateShortcut($_.FullName)
        [PSCustomObject]@{
            Name = $_.Name
            Target = $shortcut.TargetPath
            Arguments = $shortcut.Arguments
            WorkingDirectory = $shortcut.WorkingDirectory
            WindowStyle = $shortcut.WindowStyle
        }
    } |
    Format-List

Write-Output "=== PORT 1234 ==="
netstat -ano | Select-String "LISTENING" | Select-String ":1234"

Write-Output "=== RELATED PROCESSES ==="
Get-Process |
    Where-Object { $_.ProcessName -match "Bionic|LM Studio|lms|powershell|node" } |
    Select-Object Id, ProcessName, StartTime, MainWindowTitle, Path |
    Format-Table -AutoSize

#!/bin/bash
LOG_FILE="/root/myserver/gateway.log"
echo "[WORKFLOW] -----------------------------------------" >> $LOG_FILE
echo "[WORKFLOW] Starting automated update workflow" >> $LOG_FILE

# Phase 1: NUC Update
echo "[WORKFLOW] Updating NUC (Alpine Linux)" >> $LOG_FILE
apk update >> $LOG_FILE 2>&1
apk upgrade >> $LOG_FILE 2>&1

# Phase 2: Wake Devices
echo "[WORKFLOW] Waking Tower PC (50:9A:4C:2E:AD:D7)" >> $LOG_FILE
for i in 1 2 3 4 5; do
    ether-wake -b 50:9A:4C:2E:AD:D7
    sleep 1
done

echo "[WORKFLOW] Waking Intel Mac (3c:07:54:70:42:33)" >> $LOG_FILE
for i in 1 2 3 4 5; do
    ether-wake -b 3c:07:54:70:42:33
    sleep 1
done

echo "[WORKFLOW] Waking Linux HP (b0:0c:d1:ec:7e:6a)" >> $LOG_FILE
for i in 1 2 3 4 5; do
    ether-wake -b b0:0c:d1:ec:7e:6a
    sleep 1
done

echo "[WORKFLOW] Waiting 90 seconds for devices to fully boot..." >> $LOG_FILE
sleep 90

# Phase 3: Automated Upgrades
# ==========================================
# Tower PC (Windows + WSL)
echo "[WORKFLOW] Updating Tower PC Winget Apps" >> $LOG_FILE
ssh -o StrictHostKeyChecking=no -i /home/avanek/.ssh/id_ed25519 -o ConnectTimeout=30 avanek@100.74.184.17 "winget upgrade --all --silent --accept-package-agreements --accept-source-agreements" >> $LOG_FILE 2>&1

echo "[WORKFLOW] Updating Tower PC WSL Distros (Homebrew)" >> $LOG_FILE
ssh -o StrictHostKeyChecking=no -i /home/avanek/.ssh/id_ed25519 -o ConnectTimeout=30 avanek@100.74.184.17 "powershell.exe -Command \"wsl -l -q | ForEach-Object { \$_ -replace '\\x00', '' } | ForEach-Object { \$_.Trim() } | Where-Object { \$_ } | ForEach-Object { Write-Output \\\"Updating \$_\\\"; wsl -d \$_ -e bash -l -c '/home/linuxbrew/.linuxbrew/bin/brew upgrade' }\"" >> $LOG_FILE 2>&1

echo "[WORKFLOW] Installing Windows OS Updates" >> $LOG_FILE
ssh -o StrictHostKeyChecking=no -i /home/avanek/.ssh/id_ed25519 -o ConnectTimeout=30 avanek@100.74.184.17 "powershell.exe -Command \"Install-WindowsUpdate -AcceptAll -AutoReboot\"" >> $LOG_FILE 2>&1

# ==========================================
# Intel Mac (MacPorts)
echo "[WORKFLOW] Updating Intel Mac (MacPorts)" >> $LOG_FILE
ssh -o StrictHostKeyChecking=no -i /home/avanek/.ssh/id_ed25519 -o ConnectTimeout=30 avanek@192.168.0.133 "sudo port selfupdate && sudo port upgrade outdated" >> $LOG_FILE 2>&1

# ==========================================
# Linux HP (APT & Homebrew)
echo "[WORKFLOW] Updating Linux HP (APT & Homebrew)" >> $LOG_FILE
ssh -o StrictHostKeyChecking=no -i /home/avanek/.ssh/id_ed25519 -o ConnectTimeout=30 avanek@100.110.13.11 "sudo apt-get update && sudo DEBIAN_FRONTEND=noninteractive apt-get upgrade -y && /home/linuxbrew/.linuxbrew/bin/brew upgrade" >> $LOG_FILE 2>&1

# Phase 4: Restart Everything
# ==========================================
echo "[WORKFLOW] Restarting Intel Mac" >> $LOG_FILE
ssh -o StrictHostKeyChecking=no -i /home/avanek/.ssh/id_ed25519 -o ConnectTimeout=10 avanek@192.168.0.133 "sudo shutdown -r now" >> $LOG_FILE 2>&1

echo "[WORKFLOW] Restarting Tower PC" >> $LOG_FILE
ssh -o StrictHostKeyChecking=no -i /home/avanek/.ssh/id_ed25519 -o ConnectTimeout=10 avanek@100.74.184.17 "shutdown /r /t 0" >> $LOG_FILE 2>&1

echo "[WORKFLOW] Restarting Linux HP" >> $LOG_FILE
ssh -o StrictHostKeyChecking=no -i /home/avanek/.ssh/id_ed25519 -o ConnectTimeout=10 avanek@100.110.13.11 "sudo reboot" >> $LOG_FILE 2>&1

echo "[WORKFLOW] Restarting NUC" >> $LOG_FILE
reboot

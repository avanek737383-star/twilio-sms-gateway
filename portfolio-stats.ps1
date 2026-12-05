$ErrorActionPreference = "Stop"

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Threading;

public static class PortfolioSystemMetrics
{
    [StructLayout(LayoutKind.Sequential)]
    private struct FILETIME
    {
        public uint Low;
        public uint High;
        public ulong Value { get { return ((ulong)High << 32) | Low; } }
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
    private class MEMORYSTATUSEX
    {
        public uint Length = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX));
        public uint MemoryLoad;
        public ulong TotalPhysical;
        public ulong AvailablePhysical;
        public ulong TotalPageFile;
        public ulong AvailablePageFile;
        public ulong TotalVirtual;
        public ulong AvailableVirtual;
        public ulong AvailableExtendedVirtual;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetSystemTimes(out FILETIME idle, out FILETIME kernel, out FILETIME user);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Auto)]
    private static extern bool GlobalMemoryStatusEx([In, Out] MEMORYSTATUSEX status);

    public static double CpuPercent(int sampleMilliseconds)
    {
        FILETIME idle1, kernel1, user1, idle2, kernel2, user2;
        if (!GetSystemTimes(out idle1, out kernel1, out user1)) return -1;
        Thread.Sleep(sampleMilliseconds);
        if (!GetSystemTimes(out idle2, out kernel2, out user2)) return -1;
        ulong idle = idle2.Value - idle1.Value;
        ulong total = (kernel2.Value - kernel1.Value) + (user2.Value - user1.Value);
        return total == 0 ? 0 : 100.0 * (total - idle) / total;
    }

    public static double MemoryPercent()
    {
        var status = new MEMORYSTATUSEX();
        return GlobalMemoryStatusEx(status) ? (double)status.MemoryLoad : -1.0;
    }
}
"@

$cpu = [PortfolioSystemMetrics]::CpuPercent(400)
$memory = [PortfolioSystemMetrics]::MemoryPercent()

$gpuUtilization = $null
$gpuMemoryUsed = $null
$gpuMemoryTotal = $null
$gpuTemperature = $null

try {
    $gpuValues = (& nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits | Select-Object -First 1) -split ","
    if ($gpuValues.Count -ge 4) {
        $gpuUtilization = [double]$gpuValues[0].Trim()
        $gpuMemoryUsed = [double]$gpuValues[1].Trim()
        $gpuMemoryTotal = [double]$gpuValues[2].Trim()
        $gpuTemperature = [double]$gpuValues[3].Trim()
    }
} catch {
    # GPU fields remain null when NVIDIA telemetry is unavailable.
}

[pscustomobject]@{
    cpu_percent = [math]::Round($cpu, 1)
    memory_percent = [math]::Round($memory, 1)
    gpu_percent = $gpuUtilization
    gpu_memory_used_mb = $gpuMemoryUsed
    gpu_memory_total_mb = $gpuMemoryTotal
    gpu_temperature_c = $gpuTemperature
} | ConvertTo-Json -Compress

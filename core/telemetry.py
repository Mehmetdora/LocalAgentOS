from pathlib import Path
import os
import shutil
import subprocess
import time

from .store import ROOT

_last_cpu = None


def sample():
    global _last_cpu
    values = [int(v) for v in Path('/proc/stat').read_text().splitlines()[0].split()[1:9]]
    total, idle = sum(values), values[3] + values[4]
    cpu = None
    if _last_cpu and total > _last_cpu[0]:
        cpu = round(100 * (1 - (idle - _last_cpu[1]) / (total - _last_cpu[0])), 1)
    _last_cpu = total, idle
    mem = {line.split(':')[0]: int(line.split()[1]) * 1024 for line in Path('/proc/meminfo').read_text().splitlines() if len(line.split()) >= 2}
    total_mem, available = mem['MemTotal'], mem['MemAvailable']
    disk = shutil.disk_usage(ROOT)
    gpu = None
    try:
        fields = subprocess.check_output(['nvidia-smi', '--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw', '--format=csv,noheader,nounits'], text=True, stderr=subprocess.DEVNULL, timeout=3).splitlines()[0].split(', ')
        gpu = {'name': fields[0], 'utilization': float(fields[1]), 'memory_used': float(fields[2]) * 1048576,
               'memory_total': float(fields[3]) * 1048576, 'temperature': float(fields[4]), 'power': float(fields[5]) if fields[5][0].isdigit() else None}
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        pass
    return {'cpu': cpu, 'cores': os.cpu_count(), 'ram_used': total_mem - available, 'ram_total': total_mem,
            'ram_percent': round(100 * (total_mem - available) / total_mem, 1), 'gpu': gpu,
            'disk_used': disk.used, 'disk_total': disk.total, 'disk_free': disk.free, 'time': time.time()}

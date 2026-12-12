import os
import platform
import sys
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from .generator import chunk_path, generate
from .storage import DATA, RESULTS, write_json
from .validator import validate


def _peak_memory_bytes():
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ('cb', wintypes.DWORD), ('page_fault_count', wintypes.DWORD),
                ('peak_working_set_size', ctypes.c_size_t), ('working_set_size', ctypes.c_size_t),
                ('quota_peak_paged_pool_usage', ctypes.c_size_t), ('quota_paged_pool_usage', ctypes.c_size_t),
                ('quota_peak_non_paged_pool_usage', ctypes.c_size_t), ('quota_non_paged_pool_usage', ctypes.c_size_t),
                ('pagefile_usage', ctypes.c_size_t), ('peak_pagefile_usage', ctypes.c_size_t),
            ]

        current_process = ctypes.WinDLL('kernel32').GetCurrentProcess
        current_process.restype = wintypes.HANDLE
        memory_info = ctypes.WinDLL('psapi', use_last_error=True).GetProcessMemoryInfo
        memory_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD]
        memory_info.restype = wintypes.BOOL
        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if not memory_info(current_process(), ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return counters.peak_working_set_size

    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == 'darwin' else peak * 1024


def _cpu_name():
    if os.name == 'nt':
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r'HARDWARE\DESCRIPTION\System\CentralProcessor\0') as key:
                name, _ = winreg.QueryValueEx(key, 'ProcessorNameString')
                return name.strip()
        except OSError:
            pass
    elif sys.platform.startswith('linux'):
        try:
            for line in Path('/proc/cpuinfo').read_text(encoding='utf-8').splitlines():
                key, _, value = line.partition(':')
                if key.strip() == 'model name':
                    return value.strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()


def bench(rows):
    if not 0 < rows < 100_000_000:
        raise ValueError('행 수는 1~99,999,999여야 합니다.')
    directory = DATA / f'bench-{uuid4().hex[:12]}'
    directory.mkdir(parents=True)
    start = perf_counter()
    generated = generate(directory, rows=rows, workers=1)
    generated_at = perf_counter()
    checked = validate(directory, RESULTS / 'validation.json')
    checked_at = perf_counter()
    disk = sum(chunk_path(directory, index, generated['format']).stat().st_size
               for index in range(generated['chunks']))
    disk += (directory / 'manifest.json').stat().st_size
    elapsed = checked_at - start
    report = {
        'dataset': directory.name, 'rows': rows, 'chunks': generated['chunks'], 'workers': 1,
        'format': 'parquet', 'compression': 'zstd', 'validation_passed': checked['passed'],
        'generation_seconds': generated_at - start, 'validation_seconds': checked_at - generated_at,
        'seconds': elapsed, 'rows_per_second': checked['rows'] / elapsed,
        'peak_memory_bytes': _peak_memory_bytes(), 'memory_scope': '명령 프로세스의 최대 상주 메모리',
        'disk_bytes': disk, 'disk_scope': 'Parquet 청크와 새 생성 목록의 파일 크기 합계',
        'environment': {
            'cpu_name': _cpu_name(), 'logical_cpus': os.cpu_count(),
            'os': f'{platform.system()} {platform.release()}', 'python': platform.python_version(),
        },
    }
    write_json(RESULTS / 'benchmark.json', report)
    return report

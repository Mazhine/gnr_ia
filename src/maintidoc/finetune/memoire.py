"""Plafond memoire Windows (Job Object) pour les traitements lourds.

L'entrainement du reranker et les campagnes d'evaluation doivent rester sous
10 Gio de memoire privée sur la machine de developpement (carte 8 Go, RAM
partagee avec le systeme et OneDrive). Un Job Object Windows plafonne le
processus courant et ses enfants : au-dela, l'allocation echoue au lieu de
faire basculer la machine en pagination. Hors Windows, les fonctions sont des
no-op et l'appelant doit verifier les mesures de son cote.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import cast

LIMITE_RAM_GIO = 10.0
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _kernel32() -> ctypes.CDLL:
    # WinDLL n'existe que sous Windows ; l'acces dynamique garde le module
    # importable (et typable) ailleurs.
    win_dll = getattr(ctypes, "WinDLL")  # noqa: B009
    return cast(ctypes.CDLL, win_dll("kernel32", use_last_error=True))


def plafonner_memoire(limite_gio: float = LIMITE_RAM_GIO) -> int:
    """Associe le processus courant a un Job Object plafonne ; 0 hors Windows."""
    if sys.platform != "win32":
        return 0
    limite = int(limite_gio * 1024**3)
    kernel32 = _kernel32()
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

    travail = kernel32.CreateJobObjectW(None, None)
    if not travail:
        raise OSError(ctypes.get_last_error(), "CreateJobObjectW a echoue")
    informations = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    informations.BasicLimitInformation.LimitFlags = (
        _JOB_OBJECT_LIMIT_PROCESS_MEMORY
        | _JOB_OBJECT_LIMIT_JOB_MEMORY
        | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    informations.ProcessMemoryLimit = limite
    informations.JobMemoryLimit = limite
    if not kernel32.SetInformationJobObject(
        travail,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(informations),
        ctypes.sizeof(informations),
    ):
        raise OSError(ctypes.get_last_error(), "SetInformationJobObject a echoue")
    if not kernel32.AssignProcessToJobObject(travail, kernel32.GetCurrentProcess()):
        raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject a echoue")
    return int(travail)


def pic_memoire_octets(travail: int) -> int:
    """Pic de memoire privee du Job Object, en octets (0 si indisponible)."""
    if sys.platform != "win32" or not travail:
        return 0
    kernel32 = _kernel32()
    informations = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    if not kernel32.QueryInformationJobObject(
        wintypes.HANDLE(travail),
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(informations),
        ctypes.sizeof(informations),
        None,
    ):
        return 0
    return int(informations.PeakJobMemoryUsed)

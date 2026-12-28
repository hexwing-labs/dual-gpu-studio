#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

/*
 * Dual-GPU Studio — Dedicated Frame Gen Host Executable
 * -----------------------------------------------------
 * Hosts python313.dll IN-PROCESS so Windows UserGpuPreferences can pin
 * Open Frame Gen v2 specifically to the Intel(R) UHD iGPU (GpuPreference=1)
 * without affecting the user's normal python.exe.
 */

typedef int (*PyMainFunc)(int argc, wchar_t **argv);

int WINAPI wWinMain(HINSTANCE hInstance, HINSTANCE hPrevInstance, PWSTR pCmdLine, int nCmdShow) {
    (void)hInstance; (void)hPrevInstance; (void)pCmdLine; (void)nCmdShow;

    int argc = 0;
    LPWSTR *argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv || argc < 1) {
        return 1;
    }

    /* Resolve Python base directory passed via env var DUAL_GPU_PY_HOME */
    wchar_t pyHome[MAX_PATH * 2];
    DWORD len = GetEnvironmentVariableW(L"DUAL_GPU_PY_HOME", pyHome, (DWORD)(sizeof(pyHome) / sizeof(wchar_t)));
    if (len == 0 || len >= (sizeof(pyHome) / sizeof(wchar_t))) {
        MessageBoxW(NULL, L"DUAL_GPU_PY_HOME environment variable is not set.", L"FrameGen Host", MB_ICONERROR);
        LocalFree(argv);
        return 2;
    }

    SetDllDirectoryW(pyHome);

    wchar_t dllPath[MAX_PATH * 2];
    _snwprintf(dllPath, (sizeof(dllPath) / sizeof(wchar_t)) - 1, L"%ls\\python313.dll", pyHome);
    dllPath[(sizeof(dllPath) / sizeof(wchar_t)) - 1] = L'\0';

    HMODULE hPy = LoadLibraryW(dllPath);
    if (!hPy) {
        wchar_t msg[MAX_PATH * 3];
        _snwprintf(msg, (sizeof(msg) / sizeof(wchar_t)) - 1, L"Failed to load:\n%ls\nError: %lu", dllPath, GetLastError());
        MessageBoxW(NULL, msg, L"FrameGen Host", MB_ICONERROR);
        LocalFree(argv);
        return 3;
    }

    PyMainFunc pyMain = (PyMainFunc)GetProcAddress(hPy, "Py_Main");
    if (!pyMain) {
        MessageBoxW(NULL, L"Could not resolve Py_Main in python313.dll", L"FrameGen Host", MB_ICONERROR);
        FreeLibrary(hPy);
        LocalFree(argv);
        return 4;
    }

    /* Ensure Python finds its stdlib cleanly inside this host process */
    SetEnvironmentVariableW(L"PYTHONHOME", pyHome);

    int rc = pyMain(argc, argv);

    FreeLibrary(hPy);
    LocalFree(argv);
    return rc;
}

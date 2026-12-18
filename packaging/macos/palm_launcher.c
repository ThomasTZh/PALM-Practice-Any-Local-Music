/*
 * PALM native macOS Apple Silicon (arm64) launcher.
 *
 * Build on macOS with:
 *   clang -O2 -Wall -Wextra -Werror -mmacosx-version-min=12.0 -arch arm64 \
 *     -Wl,-rpath,@executable_path/../Resources/app/python/lib \
 *     -framework CoreFoundation packaging/macos/palm_launcher.c \
 *     -o PALM.app/Contents/MacOS/palm
 *
 * Resolves the app bundle path via _NSGetExecutablePath + realpath so spaces
 * and non-ASCII paths work (ignoring any inherited PALM_APP_ROOT), strips
 * macOS LaunchServices (-psn_*, -Apple*, -NS*) flags, sanitizes host Python
 * and dyld environment variables, sets PALM_DATA_DIR to
 * ~/Library/Application Support/palm without inheriting XDG_DATA_HOME, and
 * embeds bundled libpython3.11.dylib in-process via dlopen + Py_BytesMain so
 * CFBundleGetMainBundle() and the macOS menu bar keep PALM.app's identity
 * (falling back to execv() when libpython3.11.dylib is unavailable).
 */

#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <pwd.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

typedef int (*py_bytes_main_fn)(int, char **);

static int is_executable_file(const char *path) {
    struct stat st;
    if (stat(path, &st) != 0) {
        return 0;
    }
    return S_ISREG(st.st_mode) && access(path, X_OK) == 0;
}

static int is_regular_file(const char *path) {
    struct stat st;
    if (stat(path, &st) != 0) {
        return 0;
    }
    return S_ISREG(st.st_mode);
}

static int is_directory(const char *path) {
    struct stat st;
    if (stat(path, &st) != 0) {
        return 0;
    }
    return S_ISDIR(st.st_mode);
}

static void show_error_alert(const char *header, const char *message) {
    fprintf(stderr, "palm: %s: %s\n", header, message);
    if (isatty(STDERR_FILENO)) {
        return;
    }
    const char *no_alert = getenv("PALM_NO_GUI_ALERT");
    if (no_alert != NULL && no_alert[0] != '\0') {
        return;
    }
    CFStringRef cf_header = CFStringCreateWithCString(
        kCFAllocatorDefault, header, kCFStringEncodingUTF8
    );
    CFStringRef cf_message = CFStringCreateWithCString(
        kCFAllocatorDefault, message, kCFStringEncodingUTF8
    );
    if (cf_header != NULL && cf_message != NULL) {
        (void)CFUserNotificationDisplayAlert(
            0.0,
            kCFUserNotificationStopAlertLevel,
            NULL,
            NULL,
            NULL,
            cf_header,
            cf_message,
            CFSTR("OK"),
            NULL,
            NULL,
            NULL
        );
    }
    if (cf_header != NULL) {
        CFRelease(cf_header);
    }
    if (cf_message != NULL) {
        CFRelease(cf_message);
    }
}

static int parent_directory(char *path) {
    size_t len = strlen(path);
    while (len > 1 && path[len - 1] == '/') {
        path[--len] = '\0';
    }
    char *slash = strrchr(path, '/');
    if (slash == NULL) {
        return 0;
    }
    if (slash == path) {
        path[1] = '\0';
    } else {
        *slash = '\0';
    }
    return 1;
}

static int resolve_executable_path(char *out, size_t out_size) {
    char stack_buf[PATH_MAX];
    uint32_t size = (uint32_t)sizeof(stack_buf);
    char *raw = stack_buf;
    char *heap_buf = NULL;

    if (_NSGetExecutablePath(raw, &size) != 0) {
        heap_buf = (char *)malloc((size_t)size + 1U);
        if (heap_buf == NULL) {
            return 0;
        }
        if (_NSGetExecutablePath(heap_buf, &size) != 0) {
            free(heap_buf);
            return 0;
        }
        raw = heap_buf;
    }

    char *resolved = realpath(raw, NULL);
    free(heap_buf);
    if (resolved == NULL) {
        return 0;
    }
    size_t len = strlen(resolved);
    if (len + 1U > out_size) {
        free(resolved);
        return 0;
    }
    memcpy(out, resolved, len + 1U);
    free(resolved);
    return 1;
}

static int join_path(char *out, size_t out_size, const char *base, const char *suffix) {
    int written = snprintf(out, out_size, "%s/%s", base, suffix);
    return written > 0 && (size_t)written < out_size;
}

static const char *resolve_home_dir(void) {
    const char *home = getenv("HOME");
    if (home != NULL && home[0] != '\0') {
        return home;
    }
    struct passwd *pw = getpwuid(getuid());
    if (pw != NULL && pw->pw_dir != NULL && pw->pw_dir[0] != '\0') {
        (void)setenv("HOME", pw->pw_dir, 1);
        return pw->pw_dir;
    }
    return NULL;
}

static int format_shell_path(const char *path, char *out, size_t out_size) {
    if (path == NULL || path[0] == '\0' || out_size < 4U) {
        return 0;
    }
    int needs_quotes = 0;
    for (const char *p = path; *p != '\0'; ++p) {
        unsigned char c = (unsigned char)*p;
        int safe =
            (c >= 'A' && c <= 'Z') ||
            (c >= 'a' && c <= 'z') ||
            (c >= '0' && c <= '9') ||
            c == '/' || c == '.' || c == '_' || c == '+' || c == '-';
        if (!safe) {
            needs_quotes = 1;
            break;
        }
    }
    if (!needs_quotes) {
        int written = snprintf(out, out_size, "%s", path);
        return written > 0 && (size_t)written < out_size;
    }
    size_t pos = 0;
    out[pos++] = '\'';
    for (const char *p = path; *p != '\0'; ++p) {
        if (*p == '\'') {
            if (pos + 4U >= out_size) {
                return 0;
            }
            out[pos++] = '\'';
            out[pos++] = '\\';
            out[pos++] = '\'';
            out[pos++] = '\'';
        } else {
            if (pos + 2U >= out_size) {
                return 0;
            }
            out[pos++] = *p;
        }
    }
    if (pos + 2U > out_size) {
        return 0;
    }
    out[pos++] = '\'';
    out[pos] = '\0';
    return 1;
}

static int configure_environment(const char *app_root) {
    if (setenv("PALM_MODE", "packaged", 1) != 0) {
        return 0;
    }
    if (setenv("PALM_APP_ROOT", app_root, 1) != 0) {
        return 0;
    }

    /* Default data root is ~/Library/Application Support/palm; never inherit XDG_DATA_HOME. */
    const char *existing_data = getenv("PALM_DATA_DIR");
    if (existing_data == NULL || existing_data[0] == '\0') {
        const char *home = resolve_home_dir();
        if (home == NULL || home[0] == '\0') {
            return 0;
        }
        char data_dir[PATH_MAX * 2];
        if (!join_path(data_dir, sizeof(data_dir), home, "Library/Application Support/palm")) {
            return 0;
        }
        if (setenv("PALM_DATA_DIR", data_dir, 1) != 0) {
            return 0;
        }
    }

    /* Replace PYTHONPATH cleanly so host site-packages cannot pollute PALM. */
    char src_dir[PATH_MAX * 2];
    if (!join_path(src_dir, sizeof(src_dir), app_root, "src")) {
        return 0;
    }
    if (setenv("PYTHONPATH", src_dir, 1) != 0) {
        return 0;
    }

    if (setenv("PYTHONDONTWRITEBYTECODE", "1", 1) != 0 ||
        setenv("PYTHONNOUSERSITE", "1", 1) != 0 ||
        setenv("PYTHONUTF8", "1", 1) != 0 ||
        setenv("PYTHONIOENCODING", "utf-8", 1) != 0) {
        return 0;
    }

    /* Isolate embedded Python, Tcl/Tk, and dyld from host shell overrides. */
    (void)unsetenv("PYTHONHOME");
    (void)unsetenv("PYTHONUSERBASE");
    (void)unsetenv("PYTHONSTARTUP");
    (void)unsetenv("PYTHONEXECUTABLE");
    (void)unsetenv("VIRTUAL_ENV");
    (void)unsetenv("CONDA_PREFIX");
    (void)unsetenv("CONDA_DEFAULT_ENV");
    (void)unsetenv("DYLD_LIBRARY_PATH");
    (void)unsetenv("DYLD_FALLBACK_LIBRARY_PATH");
    (void)unsetenv("TCL_LIBRARY");
    (void)unsetenv("TK_LIBRARY");

    /* Explicitly bind Tcl/Tk scripts inside the bundled Python tree so
     * embedded dlopen(libpython3.11.dylib) never resolves init.tcl relative
     * to Contents/MacOS/palm. */
    static const char *const tcl_candidates[] = {
        "python/lib/tcl9.0",
        "python/lib/tcl8.6",
    };
    for (size_t i = 0; i < sizeof(tcl_candidates) / sizeof(tcl_candidates[0]); ++i) {
        char tcl_dir[PATH_MAX * 2];
        if (join_path(tcl_dir, sizeof(tcl_dir), app_root, tcl_candidates[i]) &&
            is_directory(tcl_dir)) {
            (void)setenv("TCL_LIBRARY", tcl_dir, 1);
            break;
        }
    }
    static const char *const tk_candidates[] = {
        "python/lib/tk9.0",
        "python/lib/tk8.6",
    };
    for (size_t i = 0; i < sizeof(tk_candidates) / sizeof(tk_candidates[0]); ++i) {
        char tk_dir[PATH_MAX * 2];
        if (join_path(tk_dir, sizeof(tk_dir), app_root, tk_candidates[i]) &&
            is_directory(tk_dir)) {
            (void)setenv("TK_LIBRARY", tk_dir, 1);
            break;
        }
    }
    return 1;
}

static int is_cocoa_defaults_flag(const char *arg) {
    if (arg == NULL) {
        return 0;
    }
    return strncmp(arg, "-Apple", 6) == 0 || strncmp(arg, "-NS", 3) == 0;
}

static int is_gatekeeper_dlerror(const char *err) {
    if (err == NULL || err[0] == '\0') {
        return 0;
    }
    return strstr(err, "code signature") != NULL ||
           strstr(err, "system policy") != NULL ||
           strstr(err, "quarantine") != NULL ||
           strstr(err, "not valid for use in process") != NULL ||
           strstr(err, "library load disallowed") != NULL;
}

static int run_embedded_python(
    const char *app_root,
    const char *python_bin,
    int py_argc,
    char **py_argv,
    char *err_buf,
    size_t err_size
) {
    if (err_buf != NULL && err_size > 0) {
        err_buf[0] = '\0';
    }
    char libpython_path[PATH_MAX * 2];
    if (!join_path(libpython_path, sizeof(libpython_path), app_root, "python/lib/libpython3.11.dylib") ||
        !is_regular_file(libpython_path)) {
        return -1;
    }
    void *handle = dlopen(libpython_path, RTLD_NOW | RTLD_GLOBAL);
    if (handle == NULL) {
        const char *reason = dlerror();
        if (reason != NULL) {
            fprintf(stderr, "palm: dlopen(%s) failed: %s\n", libpython_path, reason);
            if (err_buf != NULL && err_size > 0) {
                (void)snprintf(err_buf, err_size, "%s", reason);
            }
        }
        return -1;
    }
    py_bytes_main_fn bytes_main = NULL;
    *(void **)(&bytes_main) = dlsym(handle, "Py_BytesMain");
    if (bytes_main == NULL) {
        const char *reason = dlerror();
        if (reason != NULL) {
            fprintf(stderr, "palm: dlsym(Py_BytesMain) failed: %s\n", reason);
            if (err_buf != NULL && err_size > 0) {
                (void)snprintf(err_buf, err_size, "%s", reason);
            }
        }
        (void)dlclose(handle);
        return -1;
    }
    /* Guide CPython's getpath.py to <app_root>/python without setting PYTHONHOME. */
    (void)setenv("PYTHONEXECUTABLE", python_bin, 1);
    return bytes_main(py_argc, py_argv);
}

int main(int argc, char *argv[]) {
    char contents_dir[PATH_MAX * 2];
    if (!resolve_executable_path(contents_dir, sizeof(contents_dir))) {
        show_error_alert(
            "PALM could not start",
            "Could not determine the PALM.app bundle location."
        );
        return 1;
    }
    /* Strip /palm then /MacOS to obtain <bundle>/Contents. */
    if (!parent_directory(contents_dir) || !parent_directory(contents_dir)) {
        show_error_alert(
            "PALM could not start",
            "PALM.app bundle directory layout is invalid."
        );
        return 1;
    }

    /* Derive the enclosing .app bundle path (e.g. ~/Applications/PALM.app). */
    char bundle_dir[PATH_MAX * 2];
    (void)snprintf(bundle_dir, sizeof(bundle_dir), "%s", contents_dir);
    if (!parent_directory(bundle_dir)) {
        (void)snprintf(bundle_dir, sizeof(bundle_dir), "/Applications/PALM.app");
    }

    /* Always resolve the payload inside this bundle; never let PALM_APP_ROOT hijack it. */
    char app_root[PATH_MAX * 2];
    if (!join_path(app_root, sizeof(app_root), contents_dir, "Resources/app")) {
        show_error_alert("PALM could not start", "PALM.app payload path is too long.");
        return 1;
    }

    struct stat app_stat;
    if (stat(app_root, &app_stat) != 0 || !S_ISDIR(app_stat.st_mode)) {
        char message[PATH_MAX * 2 + 128];
        (void)snprintf(
            message,
            sizeof(message),
            "The PALM application payload was not found at %s. Reinstall PALM.app from the DMG or ZIP.",
            app_root
        );
        show_error_alert("PALM could not start", message);
        return 1;
    }

    if (!configure_environment(app_root)) {
        show_error_alert(
            "PALM could not start",
            "Failed to configure the packaged PALM runtime environment."
        );
        return 1;
    }

    char python_bin[PATH_MAX * 2];
    char fallback_bin[PATH_MAX * 2];
    int use_python =
        join_path(python_bin, sizeof(python_bin), app_root, "python/bin/python3.11") &&
        is_executable_file(python_bin);
    int use_fallback = 0;
    if (!use_python) {
        use_fallback =
            join_path(fallback_bin, sizeof(fallback_bin), app_root, "bin/palm") &&
            is_executable_file(fallback_bin);
    }
    if (!use_python && !use_fallback) {
        char message[PATH_MAX * 2 + 160];
        (void)snprintf(
            message,
            sizeof(message),
            "The bundled Python runtime was not found under %s. Reinstall PALM.app from the DMG or ZIP.",
            app_root
        );
        show_error_alert("PALM could not start", message);
        return 1;
    }

    /* Filter macOS LaunchServices (-psn_*) and Cocoa defaults (-Apple*, -NS*) args. */
    size_t filtered_count = 0;
    char **filtered = (char **)calloc((size_t)(argc > 0 ? argc : 1), sizeof(char *));
    if (filtered == NULL) {
        show_error_alert("PALM could not start", "Out of memory preparing launcher arguments.");
        return 1;
    }
    for (int i = 1; i < argc; ++i) {
        if (argv[i] == NULL) {
            continue;
        }
        if (strncmp(argv[i], "-psn_", 5) == 0) {
            continue;
        }
        if (is_cocoa_defaults_flag(argv[i])) {
            if (i + 1 < argc && argv[i + 1] != NULL && argv[i + 1][0] != '-') {
                ++i;
            }
            continue;
        }
        filtered[filtered_count++] = argv[i];
    }

    size_t extra_slots = use_python ? 5U : 2U;
    char **exec_argv = (char **)calloc(filtered_count + extra_slots + 1U, sizeof(char *));
    if (exec_argv == NULL) {
        free(filtered);
        show_error_alert("PALM could not start", "Out of memory building launcher command.");
        return 1;
    }

    size_t idx = 0;
    char *target = use_python ? python_bin : fallback_bin;
    char flag_s[] = "-s";
    char flag_m[] = "-m";
    char module_name[] = "basseparate.launcher";
    char flag_window[] = "--window";
    exec_argv[idx++] = target;
    if (use_python) {
        exec_argv[idx++] = flag_s;
        exec_argv[idx++] = flag_m;
        exec_argv[idx++] = module_name;
    }
    if (filtered_count == 0) {
        exec_argv[idx++] = flag_window;
    } else {
        for (size_t i = 0; i < filtered_count; ++i) {
            exec_argv[idx++] = filtered[i];
        }
    }
    exec_argv[idx] = NULL;

    char dl_err[512];
    dl_err[0] = '\0';
    if (use_python) {
        int embedded_status = run_embedded_python(
            app_root, python_bin, (int)idx, exec_argv, dl_err, sizeof(dl_err)
        );
        if (embedded_status >= 0) {
            if (embedded_status != 0 && filtered_count == 0) {
                const char *alert_shown = getenv("PALM_GUI_ALERT_SHOWN");
                if (alert_shown == NULL || alert_shown[0] == '\0') {
                    const char *data_dir = getenv("PALM_DATA_DIR");
                    char fail_msg[PATH_MAX * 2 + 256];
                    (void)snprintf(
                        fail_msg,
                        sizeof(fail_msg),
                        "PALM exited unexpectedly during startup (code %d). Check logs under %s/logs.",
                        embedded_status,
                        (data_dir != NULL && data_dir[0] != '\0')
                            ? data_dir
                            : "~/Library/Application Support/palm"
                    );
                    show_error_alert("PALM could not start", fail_msg);
                }
            }
            free(exec_argv);
            free(filtered);
            return embedded_status;
        }
        (void)unsetenv("PYTHONEXECUTABLE");
        if (is_gatekeeper_dlerror(dl_err)) {
            int needs_copy =
                strncmp(bundle_dir, "/Volumes/", 9) == 0 ||
                strstr(bundle_dir, "/AppTranslocation/") != NULL;
            char gk_msg[PATH_MAX * 2 + 768];
            if (needs_copy) {
                (void)snprintf(
                    gk_msg,
                    sizeof(gk_msg),
                    "macOS blocked a bundled unsigned library (%s). Drag PALM.app "
                    "to /Applications first, then run "
                    "\"xattr -dr com.apple.quarantine /Applications/PALM.app\" in "
                    "Terminal once and reopen PALM.app.",
                    dl_err
                );
            } else {
                char quoted_bundle[PATH_MAX * 2 + 32];
                if (!format_shell_path(bundle_dir, quoted_bundle, sizeof(quoted_bundle))) {
                    (void)snprintf(
                        quoted_bundle, sizeof(quoted_bundle), "/Applications/PALM.app"
                    );
                }
                (void)snprintf(
                    gk_msg,
                    sizeof(gk_msg),
                    "macOS blocked a bundled unsigned library (%s). Run "
                    "\"xattr -dr com.apple.quarantine %s\" in Terminal once, "
                    "then reopen PALM.app.",
                    dl_err,
                    quoted_bundle
                );
            }
            show_error_alert("PALM blocked by macOS Gatekeeper", gk_msg);
            free(exec_argv);
            free(filtered);
            return 1;
        }
    }

    execv(target, exec_argv);

    char message[PATH_MAX * 2 + 640];
    if (dl_err[0] != '\0') {
        (void)snprintf(
            message,
            sizeof(message),
            "Failed to load embedded Python (%s) and failed to execute %s: %s",
            dl_err,
            target,
            strerror(errno)
        );
    } else {
        (void)snprintf(
            message,
            sizeof(message),
            "Failed to execute %s: %s",
            target,
            strerror(errno)
        );
    }
    show_error_alert("PALM could not start", message);
    free(exec_argv);
    free(filtered);
    return 1;
}

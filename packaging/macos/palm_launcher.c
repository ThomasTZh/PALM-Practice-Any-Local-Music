/*
 * PALM native macOS Apple Silicon (arm64) launcher.
 *
 * Build on macOS with:
 *   clang -O2 -Wall -Wextra -Werror -mmacosx-version-min=11.0 -arch arm64 \
 *     -framework CoreFoundation packaging/macos/palm_launcher.c \
 *     -o PALM.app/Contents/MacOS/palm
 *
 * Resolves the app bundle path via _NSGetExecutablePath + realpath so spaces
 * and non-ASCII paths work, strips macOS LaunchServices -psn_* flags, sets
 * the packaged environment (defaulting PALM_DATA_DIR to
 * ~/Library/Application Support/palm without inheriting XDG_DATA_HOME),
 * clears host Tcl/Tk overrides, and execv()s the bundled Python launcher in
 * place so LaunchServices and the Dock keep tracking the same PID.
 */

#include <CoreFoundation/CoreFoundation.h>
#include <errno.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int is_executable_file(const char *path) {
    struct stat st;
    if (stat(path, &st) != 0) {
        return 0;
    }
    return S_ISREG(st.st_mode) && access(path, X_OK) == 0;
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
        const char *home = getenv("HOME");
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

    char src_dir[PATH_MAX * 2];
    if (!join_path(src_dir, sizeof(src_dir), app_root, "src")) {
        return 0;
    }
    const char *existing_pypath = getenv("PYTHONPATH");
    if (existing_pypath != NULL && existing_pypath[0] != '\0') {
        size_t total = strlen(src_dir) + 1U + strlen(existing_pypath) + 1U;
        char *combined = (char *)malloc(total);
        if (combined == NULL) {
            return 0;
        }
        (void)snprintf(combined, total, "%s:%s", src_dir, existing_pypath);
        int ok = setenv("PYTHONPATH", combined, 1) == 0;
        free(combined);
        if (!ok) {
            return 0;
        }
    } else if (setenv("PYTHONPATH", src_dir, 1) != 0) {
        return 0;
    }

    if (setenv("PYTHONDONTWRITEBYTECODE", "1", 1) != 0 ||
        setenv("PYTHONUTF8", "1", 1) != 0 ||
        setenv("PYTHONIOENCODING", "utf-8", 1) != 0) {
        return 0;
    }

    /* Do not let host Tcl/Tk env vars override the bundled Python's Tk runtime. */
    (void)unsetenv("TCL_LIBRARY");
    (void)unsetenv("TK_LIBRARY");
    return 1;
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

    char app_root[PATH_MAX * 2];
    const char *env_app_root = getenv("PALM_APP_ROOT");
    if (env_app_root != NULL && env_app_root[0] != '\0') {
        size_t len = strlen(env_app_root);
        if (len + 1U > sizeof(app_root)) {
            show_error_alert("PALM could not start", "PALM_APP_ROOT path is too long.");
            return 1;
        }
        memcpy(app_root, env_app_root, len + 1U);
    } else if (!join_path(app_root, sizeof(app_root), contents_dir, "Resources/app")) {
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

    /* Filter macOS LaunchServices -psn_* arguments before forwarding. */
    size_t filtered_count = 0;
    char **filtered = (char **)calloc((size_t)(argc > 0 ? argc : 1), sizeof(char *));
    if (filtered == NULL) {
        show_error_alert("PALM could not start", "Out of memory preparing launcher arguments.");
        return 1;
    }
    for (int i = 1; i < argc; ++i) {
        if (argv[i] != NULL && strncmp(argv[i], "-psn_", 5) == 0) {
            continue;
        }
        filtered[filtered_count++] = argv[i];
    }

    size_t extra_slots = use_python ? 4U : 2U;
    char **exec_argv = (char **)calloc(filtered_count + extra_slots + 1U, sizeof(char *));
    if (exec_argv == NULL) {
        free(filtered);
        show_error_alert("PALM could not start", "Out of memory building launcher command.");
        return 1;
    }

    size_t idx = 0;
    char *target = use_python ? python_bin : fallback_bin;
    char flag_m[] = "-m";
    char module_name[] = "basseparate.launcher";
    char flag_window[] = "--window";
    exec_argv[idx++] = target;
    if (use_python) {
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

    execv(target, exec_argv);

    char message[PATH_MAX * 2 + 128];
    (void)snprintf(
        message,
        sizeof(message),
        "Failed to execute %s: %s",
        target,
        strerror(errno)
    );
    show_error_alert("PALM could not start", message);
    free(exec_argv);
    free(filtered);
    return 1;
}

// Read-only probe for the J418 cellular work (docs/j418-cellular). It powers nothing on, opens no
// device file and writes nothing; every answer goes to stdout.
//
//   j418_modem_probe services      which kernel services of the modem path are registered
//   j418_modem_probe radio         what macOS's own telephony libraries make of this device
//   j418_modem_probe load <dir>    dlopen the libraries brought over from iPadOS, found under <dir>,
//                                  and look up the entry points a data-only daemon will call
//
// `load` runs the initializers of the libraries it opens and calls nothing in them. It is the only
// mode that maps code that does not ship with macOS.
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <dirent.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static const char *const kServices[] = {
    "AppleBaseband", "AppleBasebandI19", "AppleConvergedIPCICEBBControl", "AppleConvergedIPCPDPManager",
    "IOAppleConvergedIPCInterface", "AppleCellularDataPlaneInt1", "AppleIPAppender",
};

// Exported names, one per step of the sequence in offline-07 to offline-10.
static const char *const kEntryPoints[] = {
    "BBUpdaterExtremeCreate", "BBUpdaterSetOptions", "BBUpdaterExecCommand",
    "TelephonyBasebandPowerOnModem", "TelephonyBasebandGetReset",
    "_ZN9AriHostRt4InitEPKcU13block_pointerFvvEP16dispatch_queue_sj", "_ZN9AriHostRt8ShutdownEv",
    "_ZN7AriHost14RegisterClientEPKcPiP16dispatch_queue_sj",
    "_ZN3ice6Client6createEN8dispatch5queueEPKc", "_ZN3ice6Client5startEv",
    "_ZN6AriSdk21ARI_CsiModeSetReq_SDKC1Ev", "_ZN6AriSdk33ARI_IBISimAccessGetSimDataReq_SDKC1Ev",
    "_ZN6AriSdk26ARI_IBINetAttachReq_V1_SDKC1Ev", "_ZN6AriSdk33ARI_IBICallPsStartDataCallReq_SDKC1Ev",
    "_ZN6AriSdk33ARI_IBICallPsDataPathSetupReq_SDKC1Ev",
    "_ZN23ApplePDPHelperInterface11getInstanceEv",
};

#define COUNT(a) (sizeof(a) / sizeof((a)[0]))

static int services(void) {
    for (size_t i = 0; i < COUNT(kServices); i++) {
        io_iterator_t iterator = IO_OBJECT_NULL;
        unsigned count = 0;
        if (IOServiceGetMatchingServices(kIOMainPortDefault, IOServiceMatching(kServices[i]), &iterator) == KERN_SUCCESS) {
            for (io_object_t object; (object = IOIteratorNext(iterator)); IOObjectRelease(object)) count++;
            IOObjectRelease(iterator);
        }
        printf("%-32s %u\n", kServices[i], count);
    }
    return 0;
}

static int radio(void) {
    static const char *const names[] = {"TelephonyRadiosGetProduct", "TelephonyRadiosGetRadio", "TelephonyRadiosGetRadioVendor"};
    void *util = dlopen("/usr/lib/libTelephonyUtilDynamic.dylib", RTLD_LAZY | RTLD_LOCAL);
    if (!util) {
        printf("libTelephonyUtilDynamic: %s\n", dlerror());
        return 1;
    }
    for (size_t i = 0; i < COUNT(names); i++) {
        int (*function)(void) = (int (*)(void))dlsym(util, names[i]);
        if (function) printf("%-32s %d\n", names[i], function());
        else printf("%-32s missing\n", names[i]);
    }
    // Radio 8 is ICE19 in the firmwarePathSuffix table (offline-08).
    void *capabilities = dlopen("/usr/lib/libTelephonyCapabilities.dylib", RTLD_LAZY | RTLD_LOCAL);
    bool (*ice)(void) = capabilities ? (bool (*)(void))dlsym(capabilities, "_ZN12capabilities5radio3iceEv") : NULL;
    if (ice) printf("%-32s %d\n", "capabilities::radio::ice", ice());
    else printf("%-32s missing\n", "capabilities::radio::ice");
    return 0;
}

static bool isMachO(const char *path) {
    uint32_t magic = 0;
    int fd = open(path, O_RDONLY);
    if (fd < 0) return false;
    ssize_t got = read(fd, &magic, sizeof(magic));
    close(fd);
    return got == sizeof(magic) && magic == 0xfeedfacf;
}

static void append(char *list, size_t capacity, const char *dir, size_t length) {
    if (strlen(list) + length + 2 >= capacity) return;
    if (list[0]) strlcat(list, ":", capacity);
    strncat(list, dir, length);
}

// Calls visit(path) for every Mach-O file under dir. With lists given, also records where dyld
// should look: the folder of each library, and for a framework binary the folder holding X.framework.
static void walk(const char *dir, void (*visit)(const char *), char *libraries, char *frameworks, size_t capacity) {
    DIR *handle = opendir(dir);
    if (!handle) return;
    bool listed = false;
    for (struct dirent *entry; (entry = readdir(handle));) {
        if (entry->d_name[0] == '.') continue;
        char path[PATH_MAX];
        struct stat info;
        snprintf(path, sizeof(path), "%s/%s", dir, entry->d_name);
        if (lstat(path, &info) != 0) continue;
        if (S_ISDIR(info.st_mode)) {
            walk(path, visit, libraries, frameworks, capacity);
        } else if (S_ISREG(info.st_mode) && isMachO(path)) {
            if (visit) visit(path);
            if (!libraries || listed) continue;
            listed = true;
            size_t length = strlen(dir);
            const char *slash = strrchr(dir, '/');
            if (slash && length > 10 && strcmp(dir + length - 10, ".framework") == 0)
                append(frameworks, capacity, dir, (size_t)(slash - dir));
            else
                append(libraries, capacity, dir, length);
        }
    }
    closedir(handle);
}

static unsigned gOpened, gFailed;
static bool gReport;

static void openLibrary(const char *path) {
    const char *leaf = strrchr(path, '/') + 1;
    if (dlopen(path, RTLD_LAZY | RTLD_GLOBAL)) {
        gOpened++;
        if (gReport) printf("ok      %s\n", leaf);
    } else {
        gFailed++;
        if (gReport) printf("FAILED  %s: %s\n", leaf, dlerror());
    }
}

static int load(const char *dir, char **argv) {
    // The libraries name each other by their iPadOS install paths. Let dyld find them by leaf name
    // in whichever folders of the tree hold them, which takes a restart with the search paths set.
    if (!getenv("J418_PROBE_SEARCH")) {
        static char libraries[16384], frameworks[16384];
        walk(dir, NULL, libraries, frameworks, sizeof(libraries));
        setenv("DYLD_LIBRARY_PATH", libraries, 1);
        setenv("DYLD_FRAMEWORK_PATH", frameworks, 1);
        setenv("J418_PROBE_SEARCH", "1", 1);
        execv(argv[0], argv);
        perror("execv");
        return 1;
    }
    // First pass quietly, so that the order of the directory listing does not matter; then report.
    walk(dir, openLibrary, NULL, NULL, 0);
    gOpened = gFailed = 0;
    gReport = true;
    walk(dir, openLibrary, NULL, NULL, 0);
    unsigned missing = 0;
    for (size_t i = 0; i < COUNT(kEntryPoints); i++) {
        bool found = dlsym(RTLD_DEFAULT, kEntryPoints[i]) != NULL;
        missing += !found;
        printf("%s %s\n", found ? "found  " : "MISSING", kEntryPoints[i]);
    }
    printf("libraries opened %u, failed %u; entry points missing %u of %zu\n", gOpened, gFailed, missing, COUNT(kEntryPoints));
    return gFailed || missing;
}

int main(int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "services") == 0) return services();
    if (argc == 2 && strcmp(argv[1], "radio") == 0) return radio();
    if (argc == 3 && strcmp(argv[1], "load") == 0) return load(argv[2], argv);
    fprintf(stderr, "usage: %s services | radio | load <dir>\n", argv[0]);
    return 2;
}

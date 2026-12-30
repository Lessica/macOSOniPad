"""Symbol-level check of the iPadOS telephony user space against the macOS system libraries.

Starting from a set of iPadOS binaries, follow their library dependencies. A dependency that
macOS also ships is taken from macOS and every symbol imported from it is looked up in the macOS
exports. A dependency that macOS lacks joins the set to bring over, and is followed in turn.
Reads four read-only mounts. Writes nothing but its JSON report on stdout.

Not covered: Objective-C selectors, structure layouts, XPC and Mach services, runtime
configuration, and libraries named only in strings (those must be listed as roots).
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict
import json
import mmap
from pathlib import Path
import re
import struct

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC, FAT_MAGIC_64 = 0xCAFEBABE, 0xCAFEBABF
CPU_ARM64, SUBTYPE_ARM64E = 0x0100000C, 2
LC_SEGMENT_64, LC_SYMTAB, LC_DYSYMTAB, LC_ID_DYLIB = 0x19, 0x2, 0xB, 0xD
LC_DYLD_INFO, LC_DYLD_INFO_ONLY, LC_DYLD_EXPORTS_TRIE = 0x22, 0x80000022, 0x80000033
LC_RPATH = 0x8000001C
LC_DYLD_CHAINED_FIXUPS, LC_BUILD_VERSION = 0x80000034, 0x32
PLATFORM_MACOS = 1
DYLIB_COMMANDS = {0xC: "strong", 0x80000018: "weak", 0x8000001F: "reexport",
                  0x20: "lazy", 0x80000023: "upward"}
N_WEAK_REF = 0x0040
SELF, DYNAMIC_LOOKUP, MAIN_EXECUTABLE = 0, 0xFE, 0xFF
EXPORT_REEXPORT, EXPORT_STUB_AND_RESOLVER = 0x08, 0x10

IPAD_CACHE = "System/Library/Caches/com.apple.dyld/dyld_shared_cache_arm64e"
MAC_CACHE = "System/Library/dyld/dyld_shared_cache_arm64e"
SUPPORT = "/System/Library/Frameworks/CoreTelephony.framework/Support"
CATALYST = "/System/iOSSupport"

# Starting points. `daemon` is the stock iPadOS arrangement. `modem` is the smallest library set
# that names the kernel services of the two modem kexts, for a purpose-built data-only daemon.
ROOT_SETS = {
    "daemon": [f"{SUPPORT}/CommCenter", "/usr/lib/libBasebandManagerICE.dylib",
               f"{SUPPORT}/libCommCenterKCommandDrivers.dylib"],
    "modem": ["/usr/lib/libTelephonyBasebandDynamic.dylib", "/usr/lib/libBBUpdaterDynamic.dylib",
              "/usr/lib/libARI.dylib", "/usr/lib/libARIServer.dylib", "/usr/lib/libICEClient.dylib",
              "/usr/lib/libIOACIPCBB.dylib",
              "/System/Library/PrivateFrameworks/ApplePDPHelper.framework/ApplePDPHelper"],
}

# Libraries macOS ships too, but whose macOS build describes a generic Mac instead of reading the
# hardware model (docs/j418-cellular/session-01-result.md). They come from iPadOS like the rest.
REPLACED = ("/usr/lib/libTelephonyUtilDynamic.dylib", "/usr/lib/libTelephonyCapabilities.dylib")


def uleb(data, pos):
    value = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
        shift += 7


def trie_names(data):
    """All names in an export trie, with the re-exported ones mapped to (ordinal, import name)."""
    names, forwarded = set(), {}
    if not data:
        return names, forwarded
    stack, seen = [(0, b"")], set()
    while stack:
        pos, prefix = stack.pop()
        if pos in seen or pos >= len(data):
            raise ValueError("Malformed export trie")
        seen.add(pos)
        size, pos = uleb(data, pos)
        children = pos + size
        if size:
            flags, pos = uleb(data, pos)
            name = prefix.decode()
            names.add(name)
            if flags & EXPORT_REEXPORT:
                ordinal, pos = uleb(data, pos)
                end = data.index(b"\0", pos)
                forwarded[name] = (ordinal, data[pos:end].decode() or name)
        count = data[children]
        pos = children + 1
        for _ in range(count):
            end = data.index(b"\0", pos)
            child, after = uleb(data, end + 1)
            stack.append((child, prefix + data[pos:end]))
            pos = after
    return names, forwarded


def chained_imports(data):
    """(name, library ordinal, weak) for each entry of a chained-fixups import table."""
    _, _, imports, symbols, count, form, compressed = struct.unpack_from("<7I", data, 0)
    if compressed or form not in (1, 2, 3):
        raise ValueError("Unsupported chained import table")
    result = []
    for index in range(count):
        if form == 3:
            raw = struct.unpack_from("<Q", data, imports + index * 16)[0]
            ordinal, weak, name = raw & 0xFFFF, raw >> 16 & 1, raw >> 32
            if ordinal >= 0xFFF0:
                ordinal &= 0xFF
        else:
            raw = struct.unpack_from("<I", data, imports + index * (4 if form == 1 else 8))[0]
            ordinal, weak, name = raw & 0xFF, raw >> 8 & 1, raw >> 9
        end = data.index(b"\0", symbols + name)
        result.append((data[symbols + name:end].decode(), ordinal, bool(weak)))
    return result


class Image:
    """Load commands, imports and exports of one arm64e Mach-O, on disk or inside a cache."""

    def __init__(self, path, header, link):
        self.path = path
        magic, _, _, self.filetype, count, size = struct.unpack_from("<6I", header, 0)
        if magic != MH_MAGIC_64 or len(header) < 32 + size:
            raise ValueError(f"Not a 64-bit Mach-O: {path}")
        self.deps, self.rpaths, self.install_name = [], [], None
        self.code_bytes = 0
        self.platform, self.bound = None, None
        symtab = dysymtab = trie = fixups = None
        segments = {}
        pos = 32
        for _ in range(count):
            cmd, length = struct.unpack_from("<II", header, pos)
            if length < 8 or pos + length > 32 + size:
                raise ValueError(f"Malformed load command: {path}")
            if cmd == LC_SEGMENT_64:
                name = header[pos + 8:pos + 24].rstrip(b"\0").decode()
                segments[name] = struct.unpack_from("<4Q", header, pos + 24)
                if name not in ("__LINKEDIT", "__PAGEZERO"):
                    self.code_bytes += segments[name][1]
            elif cmd in DYLIB_COMMANDS or cmd == LC_ID_DYLIB or cmd == LC_RPATH:
                start = pos + struct.unpack_from("<I", header, pos + 8)[0]
                text = header[start:pos + length].split(b"\0", 1)[0].decode()
                if cmd == LC_ID_DYLIB:
                    self.install_name = text
                elif cmd == LC_RPATH:
                    self.rpaths.append(text)
                else:
                    self.deps.append((text, DYLIB_COMMANDS[cmd]))
            elif cmd == LC_SYMTAB:
                symtab = struct.unpack_from("<4I", header, pos + 8)
            elif cmd == LC_DYSYMTAB:
                dysymtab = struct.unpack_from("<6I", header, pos + 8)
            elif cmd == LC_DYLD_EXPORTS_TRIE:
                trie = struct.unpack_from("<II", header, pos + 8)
            elif cmd in (LC_DYLD_INFO, LC_DYLD_INFO_ONLY) and trie is None:
                trie = struct.unpack_from("<II", header, pos + 40)
            elif cmd == LC_DYLD_CHAINED_FIXUPS:
                fixups = struct.unpack_from("<II", header, pos + 8)
            elif cmd == LC_BUILD_VERSION:
                self.platform = struct.unpack_from("<I", header, pos + 8)[0]
            pos += length
        linkedit = segments.get("__LINKEDIT")
        if linkedit is None or symtab is None or dysymtab is None:
            raise ValueError(f"No symbol table: {path}")
        # Link data is addressed by file offset, relative to where __LINKEDIT sits.
        def data(offset, length):
            return link(linkedit[0] + offset - linkedit[2], length)
        self.exports, self.forwarded = trie_names(data(*trie) if trie and trie[1] else b"")
        # A standalone file binds through this table. Images inside a cache have none.
        if fixups and fixups[1]:
            self.bound = chained_imports(bytes(data(*fixups)))
        self.imports = []
        symoff, nsyms, stroff, strsize = symtab
        first, total = dysymtab[4], dysymtab[5]
        if first + total > nsyms:
            raise ValueError(f"Undefined symbols outside table: {path}")
        table = data(symoff + first * 16, total * 16)
        for index in range(total):
            strx, kind, _, desc, _ = struct.unpack_from("<IBBHQ", table, index * 16)
            if kind & 0x0E or strx >= strsize:
                raise ValueError(f"Unexpected undefined symbol entry: {path}")
            name = link(linkedit[0] + stroff + strx - linkedit[2], None).decode()
            self.imports.append((name, desc >> 8, bool(desc & N_WEAK_REF)))


class Cache:
    """Read-only view of a split dyld shared cache."""

    def __init__(self, main):
        self.files = []
        spans = []
        for path in sorted(main.parent.glob(main.name + "*")):
            with path.open("rb") as handle:
                view = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
            if view[:7] != b"dyld_v1":
                continue
            self.files.append(view)
            offset, count = struct.unpack_from("<II", view, 0x10)
            for index in range(count):
                address, size, fileoff = struct.unpack_from("<3Q", view, offset + index * 32)
                spans.append((address, size, view, fileoff))
        spans.sort(key=lambda span: span[0])
        self.spans, self.starts = spans, [span[0] for span in spans]
        with main.open("rb") as handle:
            head = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        offset, count = struct.unpack_from("<II", head, 0x1C0)
        if not count:
            offset, count = struct.unpack_from("<II", head, 0x18)
        self.images = {}
        for index in range(count):
            address, _, _, name, _ = struct.unpack_from("<3QII", head, offset + index * 32)
            self.images[head[name:head.find(b"\0", name)].decode()] = address
        if "/usr/lib/libSystem.B.dylib" not in self.images:
            raise ValueError(f"Unexpected cache image list: {main}")
        self.loaded = {}

    def read(self, address, length):
        """Bytes at a cache address. With length None, a NUL-terminated string."""
        index = bisect_right(self.starts, address) - 1
        if index < 0:
            raise ValueError("Address below cache")
        start, size, view, fileoff = self.spans[index]
        if address >= start + size:
            raise ValueError(f"Unmapped cache address {address:#x}")
        offset = fileoff + address - start
        if length is None:
            return view[offset:view.find(b"\0", offset)]
        if address + length > start + size:
            raise ValueError("Read crosses a cache mapping")
        return view[offset:offset + length]

    def image(self, path):
        if path not in self.loaded:
            address = self.images[path]
            size = struct.unpack_from("<I", self.read(address, 32), 20)[0]
            self.loaded[path] = Image(path, self.read(address, 32 + size), self.read)
        return self.loaded[path]


def file_image(path, label):
    """Parse the arm64e slice of a Mach-O file. Returns None for anything else."""
    with path.open("rb") as handle:
        try:
            view = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:
            return None
    base = 0
    magic = struct.unpack_from(">I", view, 0)[0] if len(view) >= 8 else 0
    if magic in (FAT_MAGIC, FAT_MAGIC_64):
        wide = magic == FAT_MAGIC_64
        base = None
        for index in range(struct.unpack_from(">I", view, 4)[0]):
            entry = struct.unpack_from(">iiQQ" if wide else ">iiII", view, 8 + index * (32 if wide else 20))
            if entry[0] == CPU_ARM64 and entry[1] & 0xFFFFFF == SUBTYPE_ARM64E:
                base = entry[2]
        if base is None:
            return None
    if len(view) < base + 32 or struct.unpack_from("<I", view, base)[0] != MH_MAGIC_64:
        return None
    size = struct.unpack_from("<I", view, base + 20)[0]
    header = view[base:base + 32 + size]
    # Image asks for link data by address. In a file that maps back to a plain slice offset.
    vmaddr = fileoff = None
    pos = 32
    for _ in range(struct.unpack_from("<I", header, 16)[0]):
        cmd, length = struct.unpack_from("<II", header, pos)
        if cmd == LC_SEGMENT_64 and header[pos + 8:pos + 24].rstrip(b"\0") == b"__LINKEDIT":
            vmaddr, _, fileoff, _ = struct.unpack_from("<4Q", header, pos + 24)
        pos += length
    if vmaddr is None:
        return None

    def link(address, length):
        offset = base + address - vmaddr + fileoff
        if length is None:
            return view[offset:view.find(b"\0", offset)]
        return view[offset:offset + length]
    return Image(label, header, link)


def without_version(path):
    return re.sub(r"(\.framework)/Versions/[^/]+/", r"\1/", path)


class System:
    """One operating system: a shared cache plus the files of its system volume."""

    def __init__(self, root, cache):
        self.root, self.cache = root.resolve(), Cache(cache)
        self.by_plain_name = {without_version(path): path for path in self.cache.images}
        self.files = {}

    def file(self, path):
        if path not in self.files:
            source = (self.root / path.lstrip("/")).resolve()
            # Absolute symlinks inside a mount must not reach the host system.
            inside = source.is_relative_to(self.root) and source.is_file()
            self.files[path] = file_image(source, path) if inside else None
        return self.files[path]

    def find(self, path):
        """Return (image, how) for an install name, or (None, None)."""
        plain = without_version(path)
        if plain in self.by_plain_name:
            return self.cache.image(self.by_plain_name[plain]), "cache"
        for candidate in (path, plain, plain.replace(".framework/", ".framework/Versions/A/", 1)):
            image = self.file(candidate)
            if image is not None:
                return image, "file"
        return None, None

    def exports(self, image, _active=None):
        """Names a client can bind to: the image's own, plus those of re-exported libraries."""
        if hasattr(image, "all_exports"):
            return image.all_exports
        active = _active or set()
        if image.path in active:
            return image.exports
        active.add(image.path)
        names = set(image.exports)
        for dep, kind in image.deps:
            if kind == "reexport":
                target, _ = self.find(expand(dep, image))
                if target is not None:
                    names |= self.exports(target, active)
        if _active is None:
            image.all_exports = names
        return names


def expand(dep, image, main=None):
    """Resolve the loader-relative forms that the system binaries here actually use."""
    folder = image.path.rsplit("/", 1)[0]
    if dep.startswith("@loader_path/"):
        return folder + dep[len("@loader_path"):]
    if dep.startswith("@executable_path/"):
        return (main or folder) + dep[len("@executable_path"):]
    if dep.startswith("@rpath/"):
        for rpath in image.rpaths:
            rpath = rpath.replace("@loader_path", folder).replace("@executable_path", main or folder)
            return rpath.rstrip("/") + dep[len("@rpath"):]
    return dep


def kind_of(name):
    if name.startswith(("_OBJC_CLASS_$_", "_OBJC_METACLASS_$_", "_OBJC_IVAR_$_", "_OBJC_EHTYPE_$_")):
        return "objc"
    if name.startswith(("__Z", "___Z")):
        return "c++"
    if name.startswith(("_$s", "_$S")):
        return "swift"
    return "c"


def analyze(ipad, mac, roots, replaced=()):
    """Walk from `roots`. Returns the libraries to bring over and the symbols macOS cannot supply.

    A library named in `replaced` is brought over even though macOS has one of its own.
    """
    replaced = {without_version(path) for path in replaced}
    bring, order = {}, []
    native = defaultdict(lambda: {"how": None, "clients": set(), "missing": defaultdict(set),
                                  "missing_weak": defaultdict(set), "symbols": 0})
    absent = defaultdict(set)
    other = defaultdict(int)
    queue = list(roots)
    for root in roots:
        if ipad.find(root)[0] is None:
            raise ValueError(f"Root not found on iPadOS: {root}")
    while queue:
        path = queue.pop(0)
        if path in bring:
            continue
        image, how = ipad.find(path)
        bring[path] = {"source": how, "mapped_bytes": image.code_bytes, "imports": len(image.imports)}
        order.append(path)
        wanted = defaultdict(list)
        for name, ordinal, weak in image.imports:
            if ordinal in (SELF, DYNAMIC_LOOKUP, MAIN_EXECUTABLE) or ordinal > len(image.deps):
                other[{SELF: "self", DYNAMIC_LOOKUP: "dynamic_lookup",
                       MAIN_EXECUTABLE: "main_executable"}.get(ordinal, "bad_ordinal")] += 1
                continue
            wanted[ordinal - 1].append((name, weak))
        for index, (dep, kind) in enumerate(image.deps):
            dep = expand(dep, image)
            if without_version(dep) in replaced and ipad.find(dep)[0] is not None:
                if dep not in bring:
                    queue.append(dep)
                continue
            target, mac_how = mac.find(dep)
            if target is None:
                target, mac_how = mac.find(CATALYST + dep)
                mac_how = mac_how and "catalyst-" + mac_how
            if target is None:
                if ipad.find(dep)[0] is None:
                    absent[dep].add(f"{path} ({kind})")
                elif dep not in bring:
                    queue.append(dep)
                continue
            record = native[without_version(target.path)]
            record["how"] = mac_how
            record["clients"].add(path)
            available = mac.exports(target)
            for name, weak in wanted.get(index, ()):
                record["symbols"] += 1
                if name not in available:
                    record["missing_weak" if weak or kind == "weak" else "missing"][name].add(path)
    gaps = {}
    for lib, record in sorted(native.items()):
        if record["missing"] or record["missing_weak"]:
            kinds = defaultdict(int)
            for name in record["missing"]:
                kinds[kind_of(name)] += 1
            gaps[lib] = {"how": record["how"], "imported": record["symbols"],
                         "missing": {name: sorted(users) for name, users in sorted(record["missing"].items())},
                         "missing_by_kind": dict(kinds),
                         "missing_weak": sorted(record["missing_weak"])}
    blocked = defaultdict(int)
    for record in gaps.values():
        for users in record["missing"].values():
            for user in users:
                blocked[user] += 1
    return {
        "roots": list(roots),
        "bring_over": {path: {**bring[path], "unresolved_strong_imports": blocked.get(path, 0)} for path in order},
        "bring_over_count": len(order),
        "bring_over_mapped_bytes": sum(item["mapped_bytes"] for item in bring.values()),
        "bring_over_loadable_as_is": sorted(path for path in order if not blocked.get(path)),
        "bring_over_despite_macos_copy": sorted(path for path in order if without_version(path) in replaced),
        "native_libraries_used": len(native),
        "native_symbols_checked": sum(record["symbols"] for record in native.values()),
        "native_from_catalyst": sorted(lib for lib, r in native.items() if (r["how"] or "").startswith("catalyst")),
        "strong_symbols_missing": sum(len(record["missing"]) for record in gaps.values()),
        "weak_symbols_missing": sum(len(record["missing_weak"]) for record in gaps.values()),
        "gaps": gaps,
        "absent_on_both": {dep: sorted(users) for dep, users in sorted(absent.items())},
        "imports_not_bound_to_a_library": dict(other),
    }


def unbound_symbols(copy, original, wanted, ipad, mac):
    """Names in a standalone file's bind table that no intended provider exports.

    The extraction tool writes every bind as a weak flat-namespace lookup. dyld then never
    refuses to load the file: a name nobody exports silently becomes a null pointer. So each
    name is checked here against the library the original image imported it from. Only names
    the original itself imported weakly may be missing.
    """
    intended = {name: (ordinal, weak) for name, ordinal, weak in original.imports}
    missing = []
    for name, ordinal, weak in copy.bound or ():
        if ordinal == DYNAMIC_LOOKUP:
            ordinal, weak = intended.get(name, (None, False))
            if ordinal is None:
                # Not in the original's import list: accept any direct dependency.
                choices = range(1, len(copy.deps) + 1)
            else:
                choices = [ordinal]
        else:
            choices = [ordinal]
        found = False
        for choice in choices:
            if choice == SELF:
                found = found or name in copy.exports
                continue
            if not 1 <= choice <= len(copy.deps):
                continue
            dep, kind = copy.deps[choice - 1]
            dep = expand(dep, copy)
            system = ipad if without_version(dep) in wanted else mac
            provider = system.find(dep)[0]
            if provider is not None and name in system.exports(provider):
                found = True
            elif kind == "weak":
                weak = True
        if not found and not weak:
            missing.append(name)
    return sorted(missing)


def verify_extracted(folder, ipad, mac, paths):
    """Check standalone copies of `paths` under `folder` against their cache originals.

    Each file must be tagged for macOS, keep the original's exports and dependency list, and
    bind every import to a symbol that macOS or another library of the set provides.
    """
    wanted = {without_version(path) for path in paths}
    report = {}
    for path in paths:
        original, _ = ipad.find(path)
        source = folder / path.lstrip("/")
        copy = file_image(source, path) if source.is_file() else None
        if copy is None:
            report[path] = {"present": False}
            continue
        binds = copy.bound or ()
        report[path] = {
            "present": True,
            "macos_platform": copy.platform == PLATFORM_MACOS,
            "has_bind_table": copy.bound is not None,
            "binds": len(binds),
            "flat_binds": sum(ordinal == DYNAMIC_LOOKUP for _, ordinal, _ in binds),
            "unbound": unbound_symbols(copy, original, wanted, ipad, mac),
            "names_not_in_original": sorted({name for name, _, _ in binds}
                                            - {name for name, _, _ in original.imports}),
            "exports_lost": sorted(original.exports - copy.exports),
            "dependencies_changed": [without_version(d) for d, _ in copy.deps]
                                    != [without_version(d) for d, _ in original.deps],
            "file_bytes": source.stat().st_size,
        }
    good = [path for path, item in report.items() if item["present"] and item["macos_platform"]
            and item["has_bind_table"] and not item["unbound"] and not item["exports_lost"]
            and not item["dependencies_changed"]]
    return {"libraries": report, "passed": sorted(good), "failed": sorted(set(paths) - set(good)),
            "binds": sum(item.get("binds", 0) for item in report.values()),
            "flat_binds": sum(item.get("flat_binds", 0) for item in report.values()),
            "total_file_bytes": sum(item.get("file_bytes", 0) for item in report.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mounts", type=Path,
                        help="Directory holding ipad_24C101, ipad_24C101_sysos, mac_26C91, mac_26C91_sysos")
    parser.add_argument("--set", action="append", choices=sorted(ROOT_SETS), help="Root set (default: all)")
    parser.add_argument("--root", action="append", default=[], help="Analyze these iPadOS paths as one extra set")
    parser.add_argument("--extracted", type=Path,
                        help="Also verify standalone copies of the modem set under this directory")
    args = parser.parse_args()
    ipad = System(args.mounts / "ipad_24C101", args.mounts / "ipad_24C101_sysos" / IPAD_CACHE)
    mac = System(args.mounts / "mac_26C91", args.mounts / "mac_26C91_sysos" / MAC_CACHE)
    report = {"scope": "Library and symbol names only. Nothing is extracted, loaded or run.",
              "ipad_cache_images": len(ipad.cache.images), "mac_cache_images": len(mac.cache.images)}
    for name in args.set or sorted(ROOT_SETS):
        report[name] = analyze(ipad, mac, ROOT_SETS[name], REPLACED)
    if args.root:
        report["custom"] = analyze(ipad, mac, args.root, REPLACED)
    if args.extracted:
        closure = list(analyze(ipad, mac, ROOT_SETS["modem"], REPLACED)["bring_over"])
        report["extracted_modem"] = verify_extracted(args.extracted, ipad, mac, closure)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

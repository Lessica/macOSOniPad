from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import j418_userland as userland

HOST_CACHE = Path("/System/Volumes/Preboot/Cryptexes/OS") / userland.MAC_CACHE


def image(path, deps=(), imports=(), exports=()):
    return SimpleNamespace(path=path, deps=list(deps), imports=list(imports), exports=set(exports),
                           rpaths=[], code_bytes=4096)


class FakeSystem:
    def __init__(self, *images):
        self.images = {item.path: item for item in images}

    def find(self, path):
        item = self.images.get(userland.without_version(path))
        return (item, "cache") if item else (None, None)

    def exports(self, item):
        names = set(item.exports)
        for dep, kind in item.deps:
            if kind == "reexport":
                names |= self.exports(self.images[dep])
        return names


class TrieTests(unittest.TestCase):
    def test_plain_and_reexported_names(self):
        trie = bytes([0, 2]) + b"_a\0" + bytes([10]) + b"_b\0" + bytes([14])
        trie += bytes([2, 0x00, 0x10, 0])                    # offset 10: regular export
        trie += bytes([5, 0x08, 3]) + b"_c\0" + bytes([0])   # offset 14: re-export of _c from library 3
        names, forwarded = userland.trie_names(trie)
        self.assertEqual(names, {"_a", "_b"})
        self.assertEqual(forwarded, {"_b": (3, "_c")})

    def test_empty_and_cyclic(self):
        self.assertEqual(userland.trie_names(b""), (set(), {}))
        with self.assertRaises(ValueError):
            userland.trie_names(bytes([0, 1]) + b"x\0" + bytes([0]))


class BindTableTests(unittest.TestCase):
    def table(self, form, entries, names):
        import struct
        width = {1: 4, 2: 8, 3: 16}[form]
        symbols = 28 + width * len(entries)
        blob = bytearray(struct.pack("<7I", 0, 0, 28, symbols, len(entries), form, 0))
        for ordinal, weak, name in entries:
            if form == 3:
                blob += struct.pack("<QQ", ordinal | weak << 16 | name << 32, 0)
            else:
                blob += struct.pack("<I", ordinal | weak << 8 | name << 9) + bytes(width - 4)
        return bytes(blob) + names

    def test_all_three_layouts(self):
        names = b"\0_first\0_second\0"
        for form in (1, 2, 3):
            special = 0xFE if form != 3 else 0xFFFE
            found = userland.chained_imports(self.table(form, [(2, 0, 1), (special, 1, 8)], names))
            self.assertEqual(found, [("_first", 2, False), ("_second", userland.DYNAMIC_LOOKUP, True)], form)

    def test_compressed_names_rejected(self):
        import struct
        with self.assertRaises(ValueError):
            userland.chained_imports(struct.pack("<7I", 0, 0, 28, 28, 0, 1, 1))


class WalkTests(unittest.TestCase):
    def setUp(self):
        self.ipad = FakeSystem(
            image("/root", deps=[("/usr/lib/libShared.dylib", "strong"), ("/usr/lib/libOnlyPad.dylib", "strong"),
                                 ("/usr/lib/libOptional.dylib", "weak"), ("/usr/lib/libNowhere.dylib", "weak")],
                  imports=[("_present", 1, False), ("_gone", 1, False), ("_maybe", 1, True),
                           ("_pad", 2, False), ("_optional", 3, False), ("_flat", userland.DYNAMIC_LOOKUP, False)]),
            image("/usr/lib/libShared.dylib"),
            image("/usr/lib/libOnlyPad.dylib", deps=[("/usr/lib/libShared.dylib", "strong")],
                  imports=[("_inner", 1, False)], exports=["_pad"]),
            image("/usr/lib/libOptional.dylib"))
        self.mac = FakeSystem(
            image("/usr/lib/libShared.dylib", deps=[("/usr/lib/libInner.dylib", "reexport")], exports=["_present"]),
            image("/usr/lib/libInner.dylib", exports=["_inner"]),
            image("/usr/lib/libOptional.dylib"))

    def test_classification(self):
        result = userland.analyze(self.ipad, self.mac, ["/root"])
        self.assertEqual(list(result["bring_over"]), ["/root", "/usr/lib/libOnlyPad.dylib"])
        self.assertEqual(result["bring_over_loadable_as_is"], ["/usr/lib/libOnlyPad.dylib"])
        self.assertEqual(result["bring_over"]["/root"]["unresolved_strong_imports"], 1)
        shared = result["gaps"]["/usr/lib/libShared.dylib"]
        self.assertEqual(shared["missing"], {"_gone": ["/root"]})
        self.assertEqual(shared["missing_weak"], ["_maybe"])
        # A symbol from a weakly linked library may be absent without stopping the load.
        self.assertEqual(result["gaps"]["/usr/lib/libOptional.dylib"]["missing"], {})
        self.assertEqual(result["gaps"]["/usr/lib/libOptional.dylib"]["missing_weak"], ["_optional"])
        self.assertEqual(result["absent_on_both"], {"/usr/lib/libNowhere.dylib": ["/root (weak)"]})
        self.assertEqual(result["imports_not_bound_to_a_library"], {"dynamic_lookup": 1})
        self.assertEqual(result["strong_symbols_missing"], 1)
        self.assertEqual(result["native_symbols_checked"], 5)

    def test_library_replaced_despite_macos_copy(self):
        result = userland.analyze(self.ipad, self.mac, ["/root"], ["/usr/lib/libShared.dylib"])
        self.assertEqual(list(result["bring_over"]),
                         ["/root", "/usr/lib/libShared.dylib", "/usr/lib/libOnlyPad.dylib"])
        self.assertEqual(result["bring_over_despite_macos_copy"], ["/usr/lib/libShared.dylib"])
        # Its symbols are no longer macOS's to supply, so the gap in the macOS copy is gone.
        self.assertNotIn("/usr/lib/libShared.dylib", result["gaps"])
        self.assertEqual(result["strong_symbols_missing"], 0)
        # Nothing on iPadOS to replace it with: macOS's copy stays in use.
        result = userland.analyze(self.ipad, self.mac, ["/usr/lib/libOptional.dylib"], ["/usr/lib/libInner.dylib"])
        self.assertEqual(result["bring_over_despite_macos_copy"], [])

    def test_reexported_symbol_resolves(self):
        result = userland.analyze(self.ipad, self.mac, ["/usr/lib/libOnlyPad.dylib"])
        self.assertEqual(result["strong_symbols_missing"], 0)

    def test_unknown_root(self):
        with self.assertRaises(ValueError):
            userland.analyze(self.ipad, self.mac, ["/missing"])

    def test_loader_relative_names(self):
        owner = SimpleNamespace(path="/a/b/Tool", rpaths=["@loader_path/../Frameworks"])
        self.assertEqual(userland.expand("@loader_path/x.dylib", owner), "/a/b/x.dylib")
        self.assertEqual(userland.expand("@rpath/F.framework/F", owner), "/a/b/../Frameworks/F.framework/F")
        self.assertEqual(userland.without_version("/S/F.framework/Versions/A/F"), "/S/F.framework/F")


class ExtractedBindTests(unittest.TestCase):
    """The extraction tool binds by flat lookup, so the intended provider is checked instead."""

    def setUp(self):
        deps = [("/usr/lib/libMac.dylib", "strong"), ("/usr/lib/libPad.dylib", "strong")]
        self.original = image("/usr/lib/libX.dylib", deps=deps, imports=[
            ("_mac", 1, False), ("_pad", 2, False), ("_stale", 1, False), ("_optional", 1, True),
            ("_wrong_home", 1, False)])
        self.ipad = FakeSystem(self.original, image("/usr/lib/libPad.dylib", exports=["_pad", "_wrong_home"]))
        self.mac = FakeSystem(image("/usr/lib/libMac.dylib", exports=["_mac", "_extra"]))
        self.wanted = {"/usr/lib/libX.dylib", "/usr/lib/libPad.dylib"}

    def copy(self, names):
        flat = userland.DYNAMIC_LOOKUP
        item = image("/usr/lib/libX.dylib", deps=self.original.deps)
        item.bound = [(name, flat, True) for name in names]
        return item

    def check(self, names):
        return userland.unbound_symbols(self.copy(names), self.original, self.wanted, self.ipad, self.mac)

    def test_resolved_through_intended_library(self):
        self.assertEqual(self.check(["_mac", "_pad"]), [])

    def test_missing_name_is_reported_despite_weak_bind(self):
        self.assertEqual(self.check(["_mac", "_stale"]), ["_stale"])

    def test_originally_weak_import_may_be_missing(self):
        self.assertEqual(self.check(["_optional"]), [])

    def test_name_exported_by_another_library_only(self):
        # A flat lookup would find it, in a library the original never meant.
        self.assertEqual(self.check(["_wrong_home"]), ["_wrong_home"])

    def test_name_added_by_the_tool(self):
        self.assertEqual(self.check(["_extra"]), [])
        self.assertEqual(self.check(["_nowhere"]), ["_nowhere"])


@unittest.skipUnless(HOST_CACHE.is_file(), "no host shared cache at the usual path")
class HostTests(unittest.TestCase):
    """A system checked against itself must come out complete."""

    @classmethod
    def setUpClass(cls):
        cls.host = userland.System(Path("/"), HOST_CACHE)

    def test_fat_file_and_cache_agree(self):
        tool = self.host.file("/bin/ls")
        self.assertTrue(tool.imports and tool.deps)
        result = userland.analyze(self.host, self.host, ["/bin/ls"])
        self.assertEqual((result["bring_over_count"], result["strong_symbols_missing"]), (1, 0))
        self.assertGreater(result["native_symbols_checked"], 20)

    def test_umbrella_reexports(self):
        system = self.host.cache.image("/usr/lib/libSystem.B.dylib")
        self.assertIn("_malloc", self.host.exports(system))
        self.assertNotIn("_malloc", system.exports)


if __name__ == "__main__":
    unittest.main()

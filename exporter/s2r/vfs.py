"""Finds materials and models in loose folders, VPK, GMA and map pakfiles."""
import glob
import io
import os
import struct
import sys
import zipfile

from . import keyvalues as kv


def norm(path):
    path = path.replace("\\", "/").lower().lstrip("/")
    while "//" in path:
        path = path.replace("//", "/")
    return path


class Folder:
    def __init__(self, root):
        self.root = root
        self.cache = {}

    def _entries(self, folder):
        if folder not in self.cache:
            try:
                names = os.listdir(folder)
            except OSError:
                names = []
            self.cache[folder] = {n.lower(): n for n in names}
        return self.cache[folder]

    def read(self, path):
        cur = self.root
        for piece in path.split("/"):
            if piece in ("", ".", ".."):
                return None
            real = self._entries(cur).get(piece)
            if real is None:
                return None
            cur = os.path.join(cur, real)
        try:
            with open(cur, "rb") as f:
                return f.read()
        except OSError:
            return None


class Vpk:
    def __init__(self, dir_path):
        self.dir_path = dir_path
        self.prefix = dir_path[: -len("_dir.vpk")] if dir_path.lower().endswith("_dir.vpk") else None
        self.files = {}
        with open(dir_path, "rb") as f:
            magic, version, tree = struct.unpack("<III", f.read(12))
            if magic != 0x55AA1234:
                raise ValueError("not a VPK directory: " + dir_path)
            header = 12
            if version == 2:
                f.read(16)
                header = 28
            data = f.read(tree)
        self.base = header + tree
        pos = 0

        def text():
            nonlocal pos
            end = data.index(b"\0", pos)
            s = data[pos:end].decode("utf-8", "replace")
            pos = end + 1
            return s

        while True:
            ext = text()
            if not ext:
                break
            while True:
                folder = text()
                if not folder:
                    break
                while True:
                    name = text()
                    if not name:
                        break
                    _, preload, archive, offset, length, _ = struct.unpack_from("<IHHIIH", data, pos)
                    pos += 18
                    pre = data[pos:pos + preload]
                    pos += preload
                    full = (folder + "/" if folder != " " else "") + name + ("." + ext if ext != " " else "")
                    self.files[norm(full)] = (pre, archive, offset, length)

    def read(self, path):
        entry = self.files.get(path)
        if entry is None:
            return None
        pre, archive, offset, length = entry
        if length == 0:
            return pre
        if archive == 0x7FFF:
            source, start = self.dir_path, self.base + offset
        elif self.prefix:
            source, start = "%s_%03d.vpk" % (self.prefix, archive), offset
        else:
            return None
        try:
            with open(source, "rb") as f:
                f.seek(start)
                return pre + f.read(length)
        except OSError:
            return None


class Gma:
    """Garry's Mod addon."""

    def __init__(self, path):
        self.path = path
        self.files = {}
        with open(path, "rb") as f:
            data = f.read()
        if data[:4] != b"GMAD":
            raise ValueError("not an uncompressed .gma file: " + path)
        version = data[4]
        pos = 5 + 16

        def text():
            nonlocal pos
            end = data.index(b"\0", pos)
            s = data[pos:end].decode("utf-8", "replace")
            pos = end + 1
            return s

        if version > 1:
            while text():
                pass
        text(), text(), text()
        pos += 4
        listed = []
        while struct.unpack_from("<I", data, pos)[0] != 0:
            pos += 4
            name = text()
            size, _ = struct.unpack_from("<qI", data, pos)
            pos += 12
            listed.append((norm(name), size))
        pos += 4
        for name, size in listed:
            self.files[name] = (pos, size)
            pos += size

    def read(self, path):
        entry = self.files.get(path)
        if entry is None:
            return None
        with open(self.path, "rb") as f:
            f.seek(entry[0])
            return f.read(entry[1])


class Pak:
    """The zip archive stored inside a BSP."""

    def __init__(self, data):
        self.files = {}
        self.zip = None
        if len(data) > 22:
            try:
                self.zip = zipfile.ZipFile(io.BytesIO(data))
                self.files = {norm(i.filename): i for i in self.zip.infolist() if not i.is_dir()}
            except zipfile.BadZipFile:
                self.zip = None

    def read(self, path):
        info = self.files.get(path)
        if info is None:
            return None
        try:
            return self.zip.read(info)
        except Exception:  # a damaged entry should not end the export
            return None


class FileSystem:
    def __init__(self, log=print):
        self.mounts = []
        self.log = log
        self.seen = set()

    def mount(self, source, front=False):
        if front:
            self.mounts.insert(0, source)
        else:
            self.mounts.append(source)

    def read(self, path):
        path = norm(path)
        for m in self.mounts:
            data = m.read(path)
            if data is not None:
                return data
        return None

    def _once(self, path):
        key = os.path.normcase(os.path.abspath(path))
        if key in self.seen:
            return False
        self.seen.add(key)
        return True

    def _mount_vpk(self, path):
        if os.path.isfile(path) and self._once(path):
            try:
                self.mount(Vpk(path))
                self.log("Mounted " + os.path.basename(path))
            except (ValueError, OSError, struct.error) as err:
                self.log("Skipped %s (%s)" % (os.path.basename(path), err))

    def mount_dir(self, folder):
        if not os.path.isdir(folder):
            return
        if self._once(folder):
            self.mount(Folder(folder))
        for path in sorted(glob.glob(os.path.join(glob.escape(folder), "*_dir.vpk"))):
            self._mount_vpk(path)

    def mount_content(self, path):
        """Mount whatever the user picked: a game, a content folder, a .vpk or a .gma."""
        if os.path.isfile(path):
            if path.lower().endswith(".gma"):
                if self._once(path):
                    self.mount(Gma(path))
                    self.log("Mounted " + os.path.basename(path))
            elif path.lower().endswith(".vpk"):
                self._mount_vpk(path)
            return
        info = os.path.join(path, "gameinfo.txt")
        if not os.path.isfile(info):
            # The user may have picked the outer folder, such as "Half-Life 2".
            inner = sorted(glob.glob(os.path.join(glob.escape(path), "*", "gameinfo.txt")))
            if inner and not os.path.isdir(os.path.join(path, "materials")):
                for item in inner:
                    self.mount_content(os.path.dirname(item))
                return
            self.mount_dir(path)
            return
        self.mount_dir(path)
        root = os.path.dirname(os.path.abspath(path))
        with open(info, "r", encoding="utf-8", errors="replace") as f:
            tree = kv.parse(f.read())
        game = tree[0][1] if tree and not isinstance(tree[0][1], str) else []
        fs = kv.first(game, "FileSystem", [])
        paths = kv.first(fs, "SearchPaths", []) if not isinstance(fs, str) else []
        for key, value in paths if not isinstance(paths, str) else []:
            if not isinstance(value, str):
                continue
            low = value.lower().replace("\\", "/")
            if low.startswith("|gameinfo_path|"):
                full = os.path.join(path, value[len("|gameinfo_path|"):])
            else:
                if low.startswith("|all_source_engine_paths|"):
                    value = value[len("|all_source_engine_paths|"):]
                full = os.path.join(root, value)
            if full.lower().endswith(".vpk"):
                self._mount_vpk(full[:-4] + "_dir.vpk")
                self._mount_vpk(full)
            elif full.endswith("*"):
                for sub in sorted(glob.glob(full)):
                    if os.path.isdir(sub):
                        self.mount_dir(sub)
                    elif sub.lower().endswith(".vpk"):
                        self._mount_vpk(sub)
            else:
                self.mount_dir(os.path.normpath(full))


def find_steam_games():
    """List of (name, folder with gameinfo.txt) for the installed Source games."""
    roots = []
    if sys.platform == "win32":
        import winreg
        for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
            for value in ("SteamPath", "InstallPath"):
                try:
                    with winreg.OpenKey(hive, key) as k:
                        roots.append(winreg.QueryValueEx(k, value)[0])
                except OSError:
                    pass
        roots.append(r"C:\Program Files (x86)\Steam")
    else:
        roots += [os.path.expanduser("~/.steam/steam"), os.path.expanduser("~/.local/share/Steam")]
    libraries = []
    for root in roots:
        libraries.append(root)
        try:
            with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="replace") as f:
                tree = kv.parse(f.read())
        except OSError:
            continue
        for _, block in tree[0][1] if tree else []:
            if not isinstance(block, str):
                path = kv.first(block, "path")
                if path:
                    libraries.append(path.replace("\\\\", "\\"))
    found, seen = [], set()
    for lib in libraries:
        pattern = os.path.join(glob.escape(os.path.join(lib, "steamapps", "common")), "*", "*", "gameinfo.txt")
        for info in sorted(glob.glob(pattern)):
            folder = os.path.dirname(info)
            key = os.path.normcase(os.path.realpath(folder))
            if key in seen:
                continue
            seen.add(key)
            found.append(("%s / %s" % (os.path.basename(os.path.dirname(folder)), os.path.basename(folder)), folder))
    return found

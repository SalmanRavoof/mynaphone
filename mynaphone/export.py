# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""Copy the library to a USB stick (or any folder), car-friendly: songs and playlists only unless asked, skip
unchanged files, write each playlist again the way car players read it, and eject the stick when it's done."""
from __future__ import annotations

import ctypes
import logging
import os
import shutil
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

log = logging.getLogger("mynaphone.export")

AUDIO = {".m4a", ".flac", ".mp3", ".opus"}
PLAYLIST = ".m3u8"
CAR_PLAYLIST = ".m3u"
LYRICS = ".lrc"


@dataclass
class ExportPlan:
    """What an export to a drive or folder will do, from `plan`. `copy` pairs each file to copy with its path in
    `dest`, and `write` pairs each car playlist's text with its path. `skip` counts the files already up to date.

    `stale` lists the files in `dest` that the export no longer has: songs that left the library or moved to another
    folder in it, their lyrics, and old playlists. Only Mynaphone's own folders on the drive are looked in, the ones
    the library has, such as Artists and Soundtracks. `remove` is `stale` when the plan was asked to remove them, and
    empty otherwise.

    The song counts are for the window: `songs` in the library, `new_songs` the drive doesn't have, `changed_songs`
    whose copy on the drive is older, and among the stale songs, `moved_songs`, whose new place is being copied, and
    `gone_songs`, which left the library. `bytes_needed` is how much more space the drive needs, after what the
    copies replace and the removals give back."""
    copy: list[tuple[Path, Path]] = field(default_factory=list)
    write: list[tuple[bytes, Path]] = field(default_factory=list)
    skip: int = 0
    stale: list[Path] = field(default_factory=list)
    remove: list[Path] = field(default_factory=list)
    bytes_to_copy: int = 0
    bytes_needed: int = 0
    songs: int = 0
    new_songs: int = 0
    changed_songs: int = 0
    moved_songs: int = 0
    gone_songs: int = 0
    playlists: int = 0

    @property
    def songs_to_copy(self) -> int:
        """The songs the export copies, new or changed."""
        return self.new_songs + self.changed_songs

    @property
    def work(self) -> int:
        """How many files the export writes or removes, for the progress bar."""
        return len(self.copy) + len(self.write) + len(self.remove)


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _same(src: Path, dst: Path) -> bool:
    try:
        a, b = src.stat(), dst.stat()
    except OSError:
        return False
    # FAT32 stores mtimes at 2 s resolution
    return a.st_size == b.st_size and abs(a.st_mtime - b.st_mtime) <= 2.5


def car_playlist(text: str, playlist: Path) -> bytes:
    """The `.m3u` copy of the M3U8 playlist `text`, for a playlist that sits at `playlist` on the drive. Car players
    such as Mazda Connect read a song's path from the drive's root, with a backslash in front and no drive letter,
    so `../Soundtracks/Leo (2023)/Ratata.m4a` becomes `\\Soundtracks\\Leo (2023)\\Ratata.m4a`. The text stays UTF-8,
    with Windows line ends, and the comment lines stay as they are."""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            out.append(s)
            continue
        song = PureWindowsPath(os.path.normpath(PureWindowsPath(playlist.parent) / PureWindowsPath(s)))
        out.append("\\" + str(song.relative_to(song.anchor)))
    return ("\r\n".join(out) + "\r\n").encode("utf-8")


def _kind(path: Path, include_lyrics: bool) -> str | None:
    ext = path.suffix.lower()
    if ext in AUDIO:
        return "song"
    if ext == PLAYLIST:
        return "playlist"
    if ext == LYRICS and include_lyrics:
        return "lyrics"
    return None


def plan(library: Path, dest: Path, include_lyrics: bool = False, mirror: bool = False) -> ExportPlan:
    """The `ExportPlan` for copying the library's songs and playlists to `dest`, and its `.lrc` files with
    `include_lyrics`. Each M3U8 playlist also gets an `.m3u` copy for car players, written by `car_playlist`. With
    `mirror`, the plan removes the stale files it finds, and without it, it only counts them."""
    p = ExportPlan()
    wanted: set[Path] = set()
    freed = 0                       # bytes the drive gets back from the files that copies replace
    new_names: Counter[str] = Counter()
    for src in sorted(library.rglob("*")):
        if not src.is_file():
            continue
        kind = _kind(src, include_lyrics)
        if kind is None:
            continue
        dst = dest / src.relative_to(library)
        wanted.add(dst)
        if kind == "song":
            p.songs += 1
        if kind == "playlist":
            p.playlists += 1
            car = dst.with_suffix(CAR_PLAYLIST)
            wanted.add(car)
            data = car_playlist(src.read_text(encoding="utf-8", errors="replace"), car)
            try:
                same = car.read_bytes() == data
            except OSError:
                same = False
            if same:
                p.skip += 1
            else:
                p.write.append((data, car))
                p.bytes_to_copy += len(data)
                freed += _size(car)
        if _same(src, dst):
            p.skip += 1
            continue
        p.copy.append((src, dst))
        p.bytes_to_copy += src.stat().st_size
        old = _size(dst)
        freed += old
        if kind == "song":
            if dst.exists():
                p.changed_songs += 1
            else:
                p.new_songs += 1
                new_names[dst.name.casefold()] += 1
    if dest.exists() and library.exists():
        for top in sorted(c.name for c in library.iterdir() if c.is_dir()):
            if not (dest / top).is_dir():
                continue
            for f in sorted((dest / top).rglob("*")):
                if not f.is_file() or f in wanted:
                    continue
                ext = f.suffix.lower()
                if ext in AUDIO:
                    if new_names[f.name.casefold()]:
                        new_names[f.name.casefold()] -= 1
                        p.moved_songs += 1
                    else:
                        p.gone_songs += 1
                elif ext == LYRICS:
                    # a lyrics file goes with its song, so it stays while the song does
                    if any(f.with_suffix(a) in wanted for a in AUDIO):
                        continue
                elif ext not in (PLAYLIST, CAR_PLAYLIST, ".part"):
                    continue
                p.stale.append(f)
    if mirror:
        p.remove = list(p.stale)
        freed += sum(_size(f) for f in p.remove)
    p.bytes_needed = max(0, p.bytes_to_copy - freed)
    return p


def free_space(dest: Path) -> int | None:
    """The free bytes on the drive `dest` is on, or None when there's no such drive."""
    for d in (dest, *dest.parents):
        try:
            if d.exists():
                return shutil.disk_usage(d).free
        except OSError:
            return None
    return None


def run(p: ExportPlan, progress=None, should_stop=None) -> tuple[int, int]:
    """Execute a plan. progress(done_files, total_files, current_name); returns (copied, removed), where copied
    counts the car playlists written too."""
    total = p.work
    done = 0
    copied = removed = 0
    for src, dst in p.copy:
        if should_stop and should_stop():
            return copied, removed
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + ".part")
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        copied += 1
        done += 1
        if progress:
            progress(done, total, dst.name)
    for data, dst in p.write:
        if should_stop and should_stop():
            return copied, removed
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        copied += 1
        done += 1
        if progress:
            progress(done, total, dst.name)
    for f in p.remove:
        if should_stop and should_stop():
            break
        try:
            f.unlink()
            removed += 1
        except OSError as e:
            log.warning("could not remove %s: %s", f, e)
        done += 1
        if progress:
            progress(done, total, f.name)
    # prune empty folders left behind by removals
    for f in sorted({x.parent for x in p.remove}, key=lambda d: -len(d.parts)):
        try:
            if f.exists() and not any(f.iterdir()):
                f.rmdir()
        except OSError:
            pass
    return copied, removed


DRIVE_REMOVABLE = 2


def _label(root: str) -> str:
    buf = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(root, buf, len(buf), None, None, None, None, 0)
    return buf.value if ok else ""


def removable_drives() -> list[dict]:
    """The drives Windows calls removable, such as USB sticks and SD cards, with their volume label, file system and
    space, for the picker. A USB hard drive counts as a fixed disk, so the dialog's folder button covers it."""
    import psutil
    out = []
    for part in psutil.disk_partitions(all=False):
        if ctypes.windll.kernel32.GetDriveTypeW(part.mountpoint) != DRIVE_REMOVABLE:
            continue
        try:
            u = shutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        out.append({"path": part.mountpoint, "label": _label(part.mountpoint), "fstype": part.fstype,
                    "free": u.free, "total": u.total, "removable": True})
    return out


def drive_name(path: str | Path, label: str = "") -> str:
    """How the window names a drive: its label and letter, such as SAL1 (F:), or the folder's own name."""
    p = Path(path)
    if p.anchor and str(p) == p.anchor:
        letter = p.drive or str(p).rstrip("\\")
        return f"{label} ({letter})" if label else f"the drive {letter}"
    return p.name or str(p)


GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
FILE_SHARE_READ, FILE_SHARE_WRITE, OPEN_EXISTING = 1, 2, 3
FSCTL_LOCK_VOLUME, FSCTL_DISMOUNT_VOLUME = 0x00090018, 0x00090020
IOCTL_STORAGE_MEDIA_REMOVAL, IOCTL_STORAGE_EJECT_MEDIA = 0x002D4804, 0x002D4808


def eject(drive: str | Path, tries: int = 20) -> str | None:
    """Eject the removable drive `drive`, such as `F:\\`, the way Eject in File Explorer does: it waits for the
    drive to be free, writes out what Windows still holds for it, and takes it offline, so it's safe to unplug.
    Returns None when it worked, or why it didn't, in words for the window."""
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.restype = wintypes.BOOL
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                    wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    letter = str(drive)[:2]
    h = k32.CreateFileW(f"\\\\.\\{letter}", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                        OPEN_EXISTING, 0, None)
    if h in (None, wintypes.HANDLE(-1).value):
        return "Windows couldn't open it, so it may be gone already"
    try:
        def ioctl(code: int, buf=None, size: int = 0) -> bool:
            n = wintypes.DWORD()
            return bool(k32.DeviceIoControl(h, code, buf, size, None, 0, ctypes.byref(n), None))

        for _ in range(tries):
            if ioctl(FSCTL_LOCK_VOLUME):
                break
            time.sleep(0.25)
        else:
            return "a program is still using it"
        if not ioctl(FSCTL_DISMOUNT_VOLUME):
            return "Windows couldn't take it offline"
        keep = ctypes.c_ubyte(0)
        ioctl(IOCTL_STORAGE_MEDIA_REMOVAL, ctypes.byref(keep), 1)
        ioctl(IOCTL_STORAGE_EJECT_MEDIA)
        log.info("ejected %s", letter)
        return None
    finally:
        k32.CloseHandle(h)

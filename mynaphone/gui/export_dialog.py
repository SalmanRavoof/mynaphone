# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Copy to USB dialog."""
from __future__ import annotations

import errno
import time
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from .. import export

NO_STICK = "Plug in a USB stick"
LABEL_ROLE = Qt.ItemDataRole.UserRole.value + 1     # a drive's volume label, kept on its item in the list


def _n(n: int, word: str) -> str:
    """`n` with `word`, made plural when it isn't 1: 1 song, 2 songs."""
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


def _size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6))} MB"


def _cap(text: str) -> str:
    """`text` with a capital The, for a sentence that opens on "the stick". A stick's or a folder's own name keeps
    its spelling."""
    return "T" + text[1:] if text.startswith("the ") else text


def _time_left(seconds: float) -> str:
    if seconds < 60:
        return "less than a minute left"
    m = round(seconds / 60)
    return "about 1 minute left" if m == 1 else f"about {m} minutes left"


class _Planner(QThread):
    """Runs `export.plan` off the window's thread, since it reads every file's size and date on the stick."""
    planned = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, token: int, library: Path, dest: Path, lyrics: bool, mirror: bool, parent=None):
        super().__init__(parent)
        self.token, self.args = token, (library, dest, lyrics, mirror)

    def run(self) -> None:
        try:
            self.planned.emit(self.token, export.plan(*self.args[:2], include_lyrics=self.args[2],
                                                      mirror=self.args[3]))
        except Exception as e:
            self.failed.emit(self.token, str(e))


class _Worker(QThread):
    progress = Signal(int, int, str)
    finished_ok = Signal(int, int)
    failed = Signal(str)

    def __init__(self, plan: export.ExportPlan, parent=None):
        super().__init__(parent)
        self.plan = plan
        self._stop = False
        self.error: Exception | None = None

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        try:
            c, r = export.run(self.plan, progress=lambda d, t, n: self.progress.emit(d, t, n),
                              should_stop=lambda: self._stop)
            self.finished_ok.emit(c, r)
        except Exception as e:
            self.error = e
            self.failed.emit(str(e))


class _Ejector(QThread):
    done = Signal(object)

    def __init__(self, drive: str, parent=None):
        super().__init__(parent)
        self.drive = drive

    def run(self) -> None:
        try:
            self.done.emit(export.eject(self.drive))
        except Exception as e:
            self.done.emit(str(e))


class ExportDialog(QDialog):
    """The Copy to USB dialog that the Library page's Copy to USB button opens. It compares `library_dir` with the
    stick you pick as soon as you pick it, and says in songs what a copy would change. Copy writes the new and changed
    files on a worker thread, and Eject then takes the stick offline so it's safe to unplug. A stick plugged in while
    the dialog is open turns up in the list by itself. With `cfg`, the two boxes start as you left them last time,
    from its `[export]` section."""
    def __init__(self, library_dir: Path, parent=None, cfg=None):
        super().__init__(parent)
        self.library_dir = library_dir
        self.cfg = cfg
        self.plan: export.ExportPlan | None = None
        self.worker: _Worker | None = None
        self.planner: _Planner | None = None
        self.ejector: _Ejector | None = None
        self._token = 0
        self._started = 0.0
        self._song_at: list[int] = []
        self._bytes_at: list[int] = []
        self._ejected: set[str] = set()
        self._planners: list[_Planner] = []
        self._note = ""                 # what happened to the last copy, said before the next comparison's news
        self.setWindowTitle("Copy to USB")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        intro = QLabel("Mynaphone copies your songs and playlists to a USB stick for your car or a phone. Each "
                       "copy after the first only adds what changed.")
        intro.setWordWrap(True)
        intro.setObjectName("muted")
        lay.addWidget(intro)

        row = QHBoxLayout()
        row.addWidget(QLabel("USB stick"))
        self.drives = QComboBox()
        self.drives.setMinimumWidth(300)
        row.addWidget(self.drives, 1)
        self.btn_browse = QPushButton("Choose a folder...")
        self.btn_browse.setToolTip("Copy to a folder, such as a memory card or a phone's music folder.")
        self.btn_browse.clicked.connect(self.browse)
        row.addWidget(self.btn_browse)
        lay.addLayout(row)

        self.ck_lyrics = QCheckBox("Copy lyrics too, for phone apps that show them")
        self.ck_lyrics.setToolTip("Copies each song's lyrics file (.lrc) along with it. Phone apps show the lyrics and "
                                  "cars skip them.")
        self.ck_mirror = QCheckBox("Take songs off the stick when they leave your library")
        self.ck_mirror.setToolTip("Removes the songs your library doesn't have anymore and their lyrics. When a song "
                                  "moves to another folder, its old copy goes too. Mynaphone only looks in its own "
                                  "folders on the stick, such as Artists. Your other files stay where they are.")
        if cfg is not None:
            self.ck_lyrics.setChecked(cfg.export.lyrics)
            self.ck_mirror.setChecked(cfg.export.remove_gone)
        lay.addWidget(self.ck_lyrics)
        lay.addWidget(self.ck_mirror)
        lay.addSpacing(4)

        self.title = QLabel("")
        self.title.setObjectName("h2")
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.hide()
        lay.addWidget(self.bar)
        self.current = QLabel("")
        self.current.setObjectName("small")
        lay.addWidget(self.current)
        lay.addStretch(1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self.reject)
        self.btn_go = QPushButton("Copy")
        self.btn_go.setObjectName("primary")
        self.btn_go.setEnabled(False)
        self.btn_go.clicked.connect(self.go)
        btns.addWidget(self.btn_close)
        btns.addWidget(self.btn_go)
        lay.addLayout(btns)

        self.drives.currentIndexChanged.connect(self.check)
        self.ck_lyrics.toggled.connect(self._option_changed)
        self.ck_mirror.toggled.connect(self._option_changed)
        self.refresh_drives()
        self.check()
        self.poll = QTimer(self)
        self.poll.setInterval(2000)
        self.poll.timeout.connect(self.refresh_drives)
        self.poll.start()

    # -- the stick --------------------------------------------------------------------------------------------------

    def refresh_drives(self) -> None:
        """Fill the stick list with the drives `export.removable_drives` finds, and keep it up to date while the
        dialog is open. A stick that turns up while the list says to plug one in becomes the choice. A folder chosen
        with Choose a folder stays on the list."""
        if self._busy():
            return
        try:
            found = export.removable_drives()
        except Exception:
            found = []
        self._ejected &= {d["path"] for d in found}     # a stick that's gone and comes back shows up again
        found = [d for d in found if d["path"] not in self._ejected]
        items = [(self._drive_label(d), d["path"], d.get("label", "")) for d in found]
        folders = [(self.drives.itemText(i), self.drives.itemData(i), "") for i in range(self.drives.count())
                   if self.drives.itemData(i) and not self._is_drive(self.drives.itemData(i))]
        items = (folders + items) or [(NO_STICK, "", "")]
        now = [(t, p) for t, p, _ in items]
        before = [(self.drives.itemText(i), self.drives.itemData(i)) for i in range(self.drives.count())]
        if now == before:
            return
        keep = self.drives.currentData()
        self.drives.blockSignals(True)
        self.drives.clear()
        for text, path, name in items:
            self.drives.addItem(text, path)
            self.drives.setItemData(self.drives.count() - 1, name, LABEL_ROLE)
        i = self.drives.findData(keep) if keep else -1
        self.drives.setCurrentIndex(max(i, 0))
        self.drives.blockSignals(False)
        if self.drives.currentData() != keep:
            self.check()

    @staticmethod
    def _is_drive(path: str) -> bool:
        p = Path(path)
        return bool(p.anchor) and str(p) == p.anchor

    @staticmethod
    def _drive_label(d: dict) -> str:
        text = f"{export.drive_name(d['path'], d.get('label', ''))}, {_size(d['free'])} free of {_size(d['total'])}"
        if d.get("fstype", "").upper() not in ("FAT32", "EXFAT", "FAT"):
            text += ", and cars usually need FAT32"
        return text

    def _dest(self) -> Path | None:
        p = self.drives.currentData()
        return Path(p) if p else None

    def _name(self) -> str:
        """What the dialog's sentences call the stick: its label, such as SAL1, or the folder's name."""
        dest = self._dest()
        if dest is not None and not self._is_drive(str(dest)):
            return dest.name or str(dest)
        return (self.drives.currentData(LABEL_ROLE) if dest is not None else "") or "the stick"

    @Slot()
    def browse(self) -> None:
        """When you press Choose a folder, put the folder you choose at the top of the list and compare with it."""
        d = QFileDialog.getExistingDirectory(self, "Choose a folder to copy your songs to")
        if d:
            self.drives.insertItem(0, str(Path(d)), str(Path(d)))
            self.drives.setCurrentIndex(0)

    # -- comparing --------------------------------------------------------------------------------------------------

    def _option_changed(self, *_) -> None:
        if self.cfg is not None and (self.cfg.export.lyrics, self.cfg.export.remove_gone) != (
                self.ck_lyrics.isChecked(), self.ck_mirror.isChecked()):
            self.cfg.export.lyrics = self.ck_lyrics.isChecked()
            self.cfg.export.remove_gone = self.ck_mirror.isChecked()
            try:
                self.cfg.save()
            except OSError:
                pass
        self.check()

    def _busy(self) -> bool:
        return any(w is not None and w.isRunning() for w in (self.worker, self.ejector))

    @Slot()
    def check(self, *_) -> None:
        """Compare the library with the stick you picked, on a `_Planner` thread, and show what a copy would change.
        Picking another stick or ticking a box runs it again, and an answer for an earlier pick is dropped."""
        if self._busy():
            return
        self._token += 1
        self.plan = None
        self.btn_go.setEnabled(False)
        self.btn_go.setText("Copy")
        self.current.setText("")
        dest = self._dest()
        if dest is None:
            self.title.setText(NO_STICK)
            self.summary.setText(self._note + "It turns up here as soon as Windows sees it. To copy to a phone or a "
                                 "folder on this PC, select Choose a folder.")
            self._note = ""
            return
        self.title.setText(f"Comparing your library with {self._name()}...")
        self.summary.setText(self._note)
        self.planner = _Planner(self._token, self.library_dir, dest, self.ck_lyrics.isChecked(),
                                self.ck_mirror.isChecked(), self)
        self.planner.planned.connect(self._planned)
        self.planner.failed.connect(self._plan_failed)
        self._planners.append(self.planner)
        self.planner.finished.connect(lambda t=self.planner: self._planners.remove(t) if t in self._planners else None)
        self.planner.start()

    @Slot(int, object)
    def _planned(self, token: int, p: export.ExportPlan) -> None:
        if token != self._token:
            return
        self.plan = p
        name = self._name()
        have = p.songs - p.new_songs
        if p.new_songs == 0:
            title = f"{name} has all {_n(p.songs, 'song')} from your library" if p.songs != 1 else \
                f"{name} has your 1 song"
        elif have == 0:
            title = f"{name} has none of your {_n(p.songs, 'song')} yet"
        else:
            title = f"{name} has {have:,} of your {_n(p.songs, 'song')}"
        lines = []
        size = _size(p.bytes_to_copy)
        if p.new_songs and p.changed_songs:
            lines.append(f"Copying adds the other {_n(p.new_songs, 'song')}, and it updates "
                         f"{_n(p.changed_songs, 'song')} that changed since your last copy. That's {size} in all.")
        elif p.new_songs:
            lines.append(f"Copying adds {'it' if p.new_songs == 1 else 'them'}, {size} in all." if have == 0 else
                         f"Copying adds the other {_n(p.new_songs, 'song')}, {size} in all.")
        elif p.changed_songs:
            lines.append(f"{_n(p.changed_songs, 'song')} changed since your last copy, so copying updates "
                         f"{'it' if p.changed_songs == 1 else 'them'}, {size} in all.")
        lines.append(self._stale_line(p))
        if not p.work and not p.stale:
            lines.append("Nothing changed since your last copy.")
        free = export.free_space(self._dest())
        fits = free is None or p.bytes_needed <= free
        if not fits:
            lines.append(f"Copying takes {_size(p.bytes_needed)} of space, and {name} has only {_size(free)} free. "
                         "Make room on it first" + (", or copy without lyrics." if self.ck_lyrics.isChecked() else "."))
        self.title.setText(_cap(title))
        self.summary.setText(self._note + " ".join(x for x in lines if x))
        self._note = ""
        if p.songs_to_copy:
            self.btn_go.setText(f"Copy {_n(p.songs_to_copy, 'song')}")
            self.btn_go.setEnabled(fits)
        elif p.work:
            self.btn_go.setText(f"Update {name}")
            self.btn_go.setEnabled(fits)
        elif self._ejectable():
            self.btn_go.setText(f"Eject {name}")
            self.btn_go.setEnabled(True)

    def _stale_line(self, p: export.ExportPlan) -> str:
        moved, gone = p.moved_songs, p.gone_songs
        if not (moved or gone):
            return ""
        what = " and ".join(x for x in (f"{_n(moved, 'song')} moved to another folder" if moved else "",
                                        f"{_n(gone, 'song')} left your library" if gone else "") if x)
        copies = "its old copy" if moved + gone == 1 else "their old copies"
        if self.ck_mirror.isChecked():
            return f"Since {what}, {copies} " + ("comes" if moved + gone == 1 else "come") + " off the stick too."
        return f"{_cap(what)}, and {copies} " + ("stays" if moved + gone == 1 else "stay") + \
               " on the stick unless you tick Take songs off the stick."

    @Slot(int, str)
    def _plan_failed(self, token: int, msg: str) -> None:
        if token == self._token:
            self.title.setText(f"Mynaphone couldn't read {self._name()}")
            self.summary.setText(msg)

    # -- copying ----------------------------------------------------------------------------------------------------

    def _ejectable(self) -> bool:
        dest = self._dest()
        return dest is not None and self._is_drive(str(dest))

    @Slot()
    def go(self) -> None:
        """The main button: Copy runs the last comparison's plan with `export.run` on a worker thread, and once
        the stick is up to date, the same button ejects it."""
        if self.plan is not None and not self.plan.work and self._ejectable():
            return self.eject()
        if self.plan is None:
            return
        p = self.plan
        self._song_at, self._bytes_at = [], []
        songs = done_bytes = 0
        for src, _ in p.copy:
            songs += src.suffix.lower() in export.AUDIO
            done_bytes += src.stat().st_size if src.exists() else 0
            self._song_at.append(songs)
            self._bytes_at.append(done_bytes)
        self.bar.setRange(0, max(1, p.work))
        self.bar.setValue(0)
        self.bar.show()
        for w in (self.btn_go, self.drives, self.btn_browse, self.ck_lyrics, self.ck_mirror):
            w.setEnabled(False)
        self.btn_go.hide()                  # Stop is the one thing to do while it copies
        self.btn_close.setText("Stop")
        self.title.setText(f"Copying to {self._name()}")
        self.summary.setText("")
        self._started = time.monotonic()
        self.worker = _Worker(p, self)
        self.worker.progress.connect(self._progress)
        self.worker.finished_ok.connect(self._done)
        self.worker.failed.connect(self._failed)
        self.worker.start()

    @Slot(int, int, str)
    def _progress(self, done: int, total: int, name: str) -> None:
        self.bar.setValue(done)
        p = self.plan
        if p is None:
            return
        if done <= len(p.copy):
            i = done - 1
            line = f"Song {self._song_at[i]:,} of {p.songs_to_copy:,}" if p.songs_to_copy else "Copying"
            spent = time.monotonic() - self._started
            if spent > 3 and self._bytes_at[i]:
                left = spent / self._bytes_at[i] * (self._bytes_at[-1] - self._bytes_at[i])
                line += f", {_time_left(left)}"
            self.summary.setText(line)
            self.current.setText(Path(name).stem)
        elif done <= len(p.copy) + len(p.write):
            self.summary.setText("Writing the playlists your car can read")
            self.current.setText("")
        else:
            self.summary.setText("Taking old copies off the stick")
            self.current.setText("")

    @Slot(int, int)
    def _done(self, copied: int, removed: int) -> None:
        stopped = self.worker is not None and self.worker._stop
        name = self._name()
        p = self.plan
        self._reset()
        if stopped:
            songs = self._song_at[min(copied, len(self._song_at)) - 1] if copied and self._song_at else 0
            kept = "That song stays" if songs == 1 else f"Those {songs:,} stay"
            self._note = (f"You stopped copying after {songs:,} of {_n(p.songs_to_copy, 'song')}. {kept} on {name}. "
                          if p and p.songs_to_copy and songs else "You stopped copying. ")
            self.check()
            return
        self.title.setText(_cap(f"{name} is up to date"))
        text = f"It has all {_n(p.songs, 'song')} from your library" if p else "It has your songs"
        if p and p.playlists:
            text += f" and your {_n(p.playlists, 'playlist')}"
        text += "."
        if self._ejectable():
            text += " Eject it before you unplug it."
            self.btn_go.setText(f"Eject {name}")
            self.btn_go.setEnabled(True)
        self.summary.setText(text)
        self.plan = export.ExportPlan(songs=p.songs if p else 0)

    @Slot(str)
    def _failed(self, msg: str) -> None:
        name = self._name()
        e = self.worker.error if self.worker else None
        self._reset()
        if isinstance(e, OSError) and (e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112)):
            self._note = f"Copying stopped when {name} ran out of space. "
        elif isinstance(e, OSError) and self._dest() is not None and not self._dest().exists():
            self._note = f"Copying stopped when {name} went away. "
        else:
            self._note = f"Copying stopped with an error from Windows, {msg.rstrip('.')}. "
        self.check()

    def _reset(self) -> None:
        self.bar.hide()
        self.current.setText("")
        for w in (self.drives, self.btn_browse, self.ck_lyrics, self.ck_mirror):
            w.setEnabled(True)
        self.btn_close.setText("Close")
        self.btn_go.setEnabled(False)
        self.btn_go.setText("Copy")
        self.btn_go.show()

    # -- ejecting ---------------------------------------------------------------------------------------------------

    @Slot()
    def eject(self) -> None:
        """Eject the stick with `export.eject` on a thread, so it's safe to unplug."""
        dest = self._dest()
        if dest is None:
            return
        self.btn_go.setEnabled(False)
        for w in (self.drives, self.btn_browse, self.ck_lyrics, self.ck_mirror):
            w.setEnabled(False)
        self.title.setText(f"Ejecting {self._name()}...")
        self.summary.setText("")
        self.ejector = _Ejector(str(dest), self)
        self.ejector.done.connect(self._ejected_done)
        self.ejector.start()

    @Slot(object)
    def _ejected_done(self, why) -> None:
        name = self._name()
        for w in (self.drives, self.btn_browse, self.ck_lyrics, self.ck_mirror):
            w.setEnabled(True)
        if why is None:
            self._ejected.add(self.drives.currentData())
            self.plan = None
            self.btn_go.setText("Copy")
            self.btn_go.setEnabled(False)
            i = self.drives.currentIndex()
            self.drives.blockSignals(True)
            self.drives.removeItem(i)
            if self.drives.count() == 0:
                self.drives.addItem(NO_STICK, "")
            self.drives.blockSignals(False)
            if self._dest() is not None:        # another stick is still in: say so, and compare with it
                self._note = f"You can take {name} out now. "
                self.check()
                return
            self.title.setText(f"You can take {name} out now")
            self.summary.setText("")
            return
        self.title.setText(_cap(f"{name} is still in use"))
        self.summary.setText(f"Windows couldn't eject it, since {why}. Close any window that shows its files, then "
                             f"select Eject {name} again.")
        self.btn_go.setText(f"Eject {name}")
        self.btn_go.setEnabled(True)

    def reject(self) -> None:
        """Close the dialog, or during a copy, stop it after the current file and keep the dialog open. Esc and the
        Close button run it, and Close reads Stop while a copy runs."""
        if self.worker is not None and self.worker.isRunning():
            self.worker.stop()
            self.summary.setText("Stopping after this song...")
            return
        if self.ejector is not None and self.ejector.isRunning():
            return
        self.poll.stop()
        for t in list(self._planners):
            t.wait(15000)
        super().reject()

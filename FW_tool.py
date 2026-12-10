#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FW Tool - unpack, optimize and repack firmware for music players
based on Hiby OS, MTouch and Fiio system (non-Android).

The firmware logic (class FirmwareTool) does not depend on Qt, the GUI is a thin
layer on top of it.
"""

import os
import re
import shutil
import subprocess
import sys
import tarfile
import traceback
import zipfile
from hashlib import md5
from urllib.parse import unquote

try:
    from PyQt5 import QtCore, QtGui, QtWidgets
    from PyQt5.QtGui import QColor
    HAVE_QT = True
    QT_IMPORT_ERROR = None
except ImportError as _qt_error:  # the GUI is unavailable, the core still works
    HAVE_QT = False
    QT_IMPORT_ERROR = _qt_error


PATH_TO_FW = ''  # path by default (folder with the update file, or the file itself)

PLAYERS = {
    "AGPTEK Rocker / Benjie T6": "rocker",
    "Cayin N3": "n3",
    "Cayin N3 Pro": "n3pro",
    "Cayin N8": "n8",
    "Fiio M3 Pro": "m3pro",
    "Fiio M3K": "m3k",
    "Fiio M5": "m5",
    "HiBy R2": "r2",
    "HiBy R3": "r3",
    "HiBy R3 Pro": "r3pro",
    "Hidizs AP60 / AP60 II / AP60 Pro": "ap60",
    "Hidizs AP80 / AP80 Pro / AP80 Pro X": "ap80",
    "Shanling M0": "m0",
    "Shanling M1": "m1",
    "Shanling M2s": "m2s",
    "Shanling M2x": "m2x",
    "Shanling M3s": "m3s",
    "Shanling M5s": "m5s",
    "Tempotec V1 / V1-A": "v1",
    "xDuoo X3 II": "x3ii",
    "xDuoo X20": "x20"
}

MODES = {
    "1. Unpacking": "unpack",
    "2. Optimizing": "optimize",
    "3. Packing": "repack",
}

# log levels -> colours
GRAY = 120, 120, 120
BLUE = 20, 20, 180
GREEN = 20, 120, 20
RED = 250, 20, 20
ORANGE = 200, 110, 0
CYAN = 20, 160, 160
LEVEL_COLORS = {'gray': GRAY, 'info': BLUE, 'ok': GREEN, 'error': RED, 'warn': ORANGE, 'start': CYAN}

# players whose update is an ISO9660 image (*.upt) with SYSTEM.UBI inside
UPT_PLAYERS = ('ap60', 'ap80', 'm1', 'm2s', 'm3s', 'n3', 'n3pro', 'n8', 'r2', 'r3', 'r3pro',
               'rocker', 'v1', 'x3ii', 'x20')
# update.bin = tar(firmware_v0.info, firmware_v0.tar.gz)
TAR_PLAYERS = ('m0', 'm2x', 'm5s')
# *.fw / *.zip with /recovery-update inside
ZIP_PLAYERS = ('m3k', 'm3pro', 'm5')
# players whose system.ubi has no name prefix
NO_PREFIX_PLAYERS = ('m0', 'm3k', 'm3pro', 'm5')

MIN_IO_SIZE = 2048      # mkfs.ubifs -m  (called PEB in the old version, value is unchanged)
LEB_SIZE = 126976       # mkfs.ubifs -e  (called LEB in the old version, value is unchanged)
PART_SIZE = 1015808     # size of one system.ubi_### part (m-series)

INFO_LINES = [
    'Tool for unpack, optimize and repack firmware for music',
    'players based on Hiby OS, MTouch and Fiio system (non-Android)\n',
    'Supported players:',
    '- AGPTEK Rocker / Benjie T6',
    '- Cayin N3 / N3 Pro',
    '- Cayin N8',
    '- Fiio M3 Pro (not tested)',
    '- Fiio M3K (not tested)',
    '- Fiio M5 (not tested)',
    '- HiBy R2',
    '- HiBy R3 / R3 Pro',
    '- Hidizs AP60 / AP60 II / AP60 Pro',
    '- Hidizs AP80 / AP80 Pro / AP80 Pro X',
    '- Shanling M0 (not tested)',
    '- Shanling M1',
    '- Shanling M2s',
    '- Shanling M2x (not tested)',
    '- Shanling M3s',
    '- Shanling M5s (not tested)',
    '- Tempotec V1 / V1-A',
    '- xDuoo X3 II',
    '- xDuoo X20\n',
    'WARNING:',
    'All modifications are use at your own risk. I can\'t be',
    'sure the modified FW will not brick your device,',
    'especially the players marked as "not tested".\n',
    'NOTE:',
    'Choose your player model, mode and the update file (*.upt, *.bin, *.fw, *.zip)',
    'or the folder that contains it (Browse buttons or type the path).',
    'The update file must have the default name (update.upt, update.bin,',
    'r3.upt, n8.upt, M3K.fw ...). Unpack, optimize and pack in this order.\n',
    'DEPENDENCIES:',
    'Linux-based system',
    'Python >= 3.6',
    'Install modules with bash:',
    '# sudo apt-get install liblzo2-dev',
    '# sudo apt-get install optipng',
    '# sudo apt-get install gcc-mipsel-linux-gnu',
    '# sudo apt install mtd-utils',
    '# pip3 install PyQt5',
    '# pip3 install pycdlib',
    '# pip3 install python-lzo',
    '# pip3 install ubi_reader\n',
]


class FwError(Exception):
    """Expected, user-readable error. Aborts the current operation."""


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def resolve_path(text):
    """
    Return (folder, selected_file_name_or_None).
    The user may type/select either the folder with the firmware or the file itself.
    """
    text = text.strip().strip('"').strip("'").strip()
    if text.startswith('file://'):
        text = unquote(text[len('file://'):])
    if not text:
        raise FwError('Path is empty. Select the firmware file or the folder that contains it.')
    path = os.path.abspath(os.path.expanduser(text))
    if os.path.isfile(path):
        return os.path.dirname(path), os.path.basename(path)
    if os.path.isdir(path):
        return path, None
    raise FwError('Selected path doesn\'t exist: {}'.format(path))


def source_file_name(player):
    """Default name of the update file of the player."""
    if player in ('n8', 'r2', 'r3', 'r3pro'):
        return '{}.upt'.format(player)
    if player in UPT_PLAYERS:
        return 'update.upt'
    if player in TAR_PLAYERS:
        return 'update.bin'
    return {'m3k': 'M3K.fw', 'm3pro': 'M3Pro.zip', 'm5': 'M5.zip'}[player]


def max_leb_count(player):
    if player in ('n8', 'r2', 'r3', 'r3pro', 'ap80', 'n3pro'):
        return 480
    if player in UPT_PLAYERS:
        return 1024
    if player in TAR_PLAYERS:
        return 720
    return 2048


def read_text(path):
    # latin-1 is a lossless byte<->str mapping, so every byte (and CRLF) is kept as is
    with open(path, 'rb') as f:
        return f.read().decode('latin-1')


def write_text(path, text):
    with open(path, 'wb') as f:
        f.write(text.encode('latin-1'))


def md5_file(path):
    h = md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def replace_span(text, span, new):
    return text[:span[0]] + new + text[span[1]:]


def remove_path(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def is_root():
    return hasattr(os, 'geteuid') and os.geteuid() == 0


def run_tool(args):
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, errors='replace')
    return proc.returncode, proc.stdout


def elf_info(path):
    """(e_type, e_machine, little_endian) for ELF files, otherwise None."""
    try:
        with open(path, 'rb') as f:
            head = f.read(20)
    except OSError:
        return None
    if len(head) < 20 or head[:4] != b'\x7fELF':
        return None
    order = 'little' if head[5] == 1 else 'big'
    return (int.from_bytes(head[16:18], order), int.from_bytes(head[18:20], order), head[5] == 1)


def is_png(path):
    try:
        with open(path, 'rb') as f:
            return f.read(8) == b'\x89PNG\r\n\x1a\n'
    except OSError:
        return False


def dir_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            full = os.path.join(root, name)
            if not os.path.islink(full):
                try:
                    total += os.path.getsize(full)
                except OSError:
                    pass
    return total


def safe_extract_tar(tar, dest):
    """extractall() that refuses members escaping the destination folder."""
    dest_real = os.path.realpath(dest)
    members = tar.getmembers()
    for m in members:
        target = os.path.realpath(os.path.join(dest, m.name))
        if target != dest_real and not target.startswith(dest_real + os.sep):
            raise FwError('Unsafe path in archive: {}'.format(m.name))
    kwargs = {}
    if hasattr(tarfile, 'tar_filter'):  # new Python: avoid the DeprecationWarning
        kwargs['filter'] = 'tar'
    tar.extractall(dest, members=members, **kwargs)


def _root_owner(tarinfo):
    tarinfo.uid = tarinfo.gid = 0
    tarinfo.uname = tarinfo.gname = 'root'
    return tarinfo


# --- patterns for the text files that carry sizes / checksums ----------------

_ROOTFS_BLOCK = re.compile(r'rootfs=\{(.*?)\}', re.DOTALL)
_MD5_IN_BLOCK = re.compile(r'md5=([0-9a-zA-Z]+)')
_ROOTFS_LEGACY = re.compile(r'rootfs={.+md5=([0-9a-zA-Z]+).+}', re.DOTALL)  # pattern of the old version
_MD5_32 = re.compile(r'(?<![0-9A-Za-z])([0-9A-Fa-f]{32})(?![0-9A-Za-z])')
_CHUNKCOUNT = re.compile(r'<chunkcount type="integer">([0-9]+)</chunkcount>')


def find_rootfs_md5(text):
    """Span of the md5 value of rootfs in UPDATE.TXT or None."""
    block = _ROOTFS_BLOCK.search(text)
    if block:
        m = _MD5_IN_BLOCK.search(text, block.start(1), block.end(1))
        if m:
            return m.span(1)
    m = _ROOTFS_LEGACY.search(text)
    return m.span(1) if m else None


def edit_update_xml(text, prefix, size, chunks):
    """Set size and chunkcount of {prefix}system.ubi in update.xml. Only these two values are touched."""
    size_re = re.compile(r'<image><name type="opaque">' + re.escape(prefix) +
                         r'system\.ubi</name>.*?<size>([0-9]+)</size>', re.DOTALL)
    m = size_re.search(text)
    if not m:
        raise FwError('update.xml: can\'t find <size> of {}system.ubi'.format(prefix))
    old_size = m.group(1)
    text = replace_span(text, m.span(1), str(size))
    c = _CHUNKCOUNT.search(text, m.start(1) + len(str(size)))
    if not c:
        raise FwError('update.xml: can\'t find <chunkcount> of {}system.ubi'.format(prefix))
    old_chunks = c.group(1)
    text = replace_span(text, c.span(1), str(chunks))
    return text, old_size, old_chunks


# --------------------------------------------------------------------------
# the firmware logic
# --------------------------------------------------------------------------

class FirmwareTool(object):

    def __init__(self, log):
        """log(text, level): level is one of LEVEL_COLORS keys"""
        self._log = log

    def log(self, text, level='info'):
        self._log(str(text), level)

    # ---- entry point -------------------------------------------------------

    def execute(self, mode, player, path_text):
        self.log('{0}START{0}'.format('-' * 10), 'start')
        try:
            folder, selected = resolve_path(path_text)
            if mode not in ('unpack', 'optimize', 'repack'):
                raise FwError('Unknown mode: {}'.format(mode))
            if player not in UPT_PLAYERS + TAR_PLAYERS + ZIP_PLAYERS:
                raise FwError('Unknown player name: {}'.format(player))
            if mode == 'unpack' and selected is not None and selected != source_file_name(player):
                raise FwError('This player expects the update file to be named "{}", but "{}" was selected. '
                              'Rename the file (or select the right player).'.format(source_file_name(player), selected))
            getattr(self, mode)(player, folder)
        except FwError as e:
            self.log('[ERROR]: {}'.format(e), 'error')
        except Exception:
            self.log('[ERROR]: Unexpected error, the operation was aborted:\n{}'.format(traceback.format_exc()), 'error')
        self.log('{0}END{0}'.format('-' * 10), 'start')

    # ---- shared pieces -----------------------------------------------------

    def _need_pycdlib(self):
        try:
            import pycdlib
        except Exception:
            raise FwError('Please install PyCdlib to use this mode: # pip3 install pycdlib')
        return pycdlib

    def _need_ubireader(self):
        try:
            from ubireader.ubifs import ubifs
            from ubireader.ubi_io import ubi_file
            from ubireader.ubifs.output import extract_files
        except Exception:
            raise FwError('Please install UBI Reader and dependencies to use this mode: '
                          '# sudo apt-get install liblzo2-dev ; # pip3 install python-lzo ; # pip3 install ubi_reader')
        return ubifs, ubi_file, extract_files

    def _warn_not_root(self):
        if not is_root():
            self.log('[WARNING]: Not running as root: owners and device nodes of the files can\'t be preserved '
                     'exactly. On packing all files get owner root (mkfs.ubifs -U).', 'warn')

    def _prepare_dirs(self, folder, player):
        """Recreate empty /system and /<player> folders."""
        for name in ('system', player):
            path = os.path.join(folder, name)
            if os.path.lexists(path):
                self.log('[WARNING]: Removing existing {}'.format(path), 'warn')
                remove_path(path)
            os.mkdir(path)

    def _extract_ubifs(self, ubi_path, out_dir, label):
        ubifs, ubi_file, extract_files = self._need_ubireader()
        self.log('[INFO]: Info about {} file:'.format(label), 'info')
        ufile_obj = ubi_file(ubi_path, 1)
        ubifs_obj = ubifs(ufile_obj)
        try:  # purely informational, never fatal
            for text in (ubifs_obj.display(), ubifs_obj.superblock_node.display('\t')):
                if isinstance(text, str) and text:
                    self.log(text if text is not None else '', 'ok')
        except Exception as e:
            self.log('[WARNING]: Can\'t display UBIFS info: {}'.format(e), 'warn')
        self.log('[INFO]: Extracting {} file to /system folder'.format(label), 'info')
        extract_files(ubifs_obj, out_dir, True)  # True = keep permissions (was '-k')

    def _rename_original(self, folder, upt_file):
        base, ext = upt_file.rsplit('.', 1)
        new_name = '{}_orig.{}'.format(base, ext)
        n = 2
        while os.path.lexists(os.path.join(folder, new_name)):  # never overwrite an earlier backup
            new_name = '{}_orig{}.{}'.format(base, n, ext)
            n += 1
        self.log('[INFO]: Rename original update file to: {}'.format(new_name), 'info')
        os.rename(os.path.join(folder, upt_file), os.path.join(folder, new_name))

    def _mkfs_ubifs(self, src_dir, out_file, max_leb_cnt):
        tool = shutil.which('mkfs.ubifs')
        if not tool:
            raise FwError('mkfs.ubifs not found. Install MTD Utilities: # sudo apt install mtd-utils')
        if os.path.lexists(out_file):
            os.remove(out_file)  # a stale image must never be mistaken for the new one
        args = [tool, '-r', src_dir, '-m', str(MIN_IO_SIZE), '-e', str(LEB_SIZE), '-c', str(max_leb_cnt), '-o', out_file]
        if not is_root():
            args.append('-U')
        rc, output = run_tool(args)
        if output.strip():
            self.log(output.strip(), 'gray')
        if rc != 0 or not os.path.isfile(out_file) or os.path.getsize(out_file) == 0:
            raise FwError('mkfs.ubifs failed (exit code {}). The /system folder probably doesn\'t fit into '
                          'the allowed size ({} LEBs). Nothing was packed.'.format(rc, max_leb_cnt))
        if os.path.getsize(out_file) % LEB_SIZE != 0:
            self.log('[WARNING]: Size of {} is not a multiple of the LEB size'.format(out_file), 'warn')

    def _list_update_zips(self, nand_dir):
        indices = []
        for name in os.listdir(nand_dir):
            m = re.fullmatch(r'update([0-9]+)\.zip', name)
            if m:
                indices.append(int(m.group(1)))
        indices.sort()
        if 0 not in indices:
            raise FwError('update000.zip not found in {}'.format(nand_dir))
        return indices

    # ---- unpack ------------------------------------------------------------

    def unpack(self, player, path_to_fw):
        '''
        Unpack *.upt or *.bin file from /Firmware folder
        to /system and /player folders

        Make sure the PyCdlib, UBI Reader and dependencies have been installed:
        # pip3 install pycdlib
        # sudo apt-get install liblzo2-dev
        # pip3 install python-lzo
        # pip3 install ubi_reader
        '''
        self.log(self.unpack.__doc__, 'gray')
        if player in UPT_PLAYERS:
            self._unpack_iso(player, path_to_fw)
        else:
            self._unpack_nand(player, path_to_fw)
        self.log('[INFO]: Firmware unpacked. Done!', 'info')

    def _unpack_iso(self, player, folder):
        upt_file = source_file_name(player)
        src = os.path.join(folder, upt_file)
        if not os.path.isfile(src):
            raise FwError('Can\'t find {} file in {}'.format(upt_file, folder))  # checked BEFORE anything is deleted
        pycdlib = self._need_pycdlib()
        self._need_ubireader()
        self._warn_not_root()

        self._prepare_dirs(folder, player)
        pdir = os.path.join(folder, player)

        self.log('[INFO]: Extracting {} file:'.format(upt_file), 'info')
        iso = pycdlib.PyCdlib()
        iso.open(src)
        try:
            for child in iso.list_children(iso_path='/'):
                if not child.is_file():
                    continue
                ident = child.file_identifier().decode('UTF-8')
                name = ident.rsplit(';', 1)[0] if ';' in ident else ident  # strip ";1"
                local = os.path.join(pdir, name)
                self.log(local, 'ok')
                iso.get_file_from_iso(iso_path='/' + ident, local_path=local)
        finally:
            iso.close()

        ubi_path = os.path.join(pdir, 'SYSTEM.UBI')
        if not os.path.isfile(ubi_path):
            raise FwError('SYSTEM.UBI not found inside {}'.format(upt_file))
        self._extract_ubifs(ubi_path, os.path.join(folder, 'system'), 'SYSTEM.UBI')
        self._rename_original(folder, upt_file)

    def _unpack_nand(self, player, folder):
        prefix = '' if player in NO_PREFIX_PLAYERS else player
        upt_file = source_file_name(player)
        src = os.path.join(folder, upt_file)
        if not os.path.isfile(src):
            raise FwError('Can\'t find {} file in {}'.format(upt_file, folder))
        self._need_ubireader()
        self._warn_not_root()

        self._prepare_dirs(folder, player)
        pdir = os.path.join(folder, player)
        ubi_dir = os.path.join(pdir, 'ubi')
        os.mkdir(ubi_dir)

        try:
            if player in TAR_PLAYERS:
                self.log('[INFO]: Extracting {} file'.format(upt_file), 'info')
                with tarfile.open(src, 'r:*') as tar:
                    self.log('[INFO]: Archive members: {}'.format(', '.join(tar.getnames())), 'gray')
                    safe_extract_tar(tar, pdir)
                inner = os.path.join(pdir, 'firmware_v0.tar.gz')
                if not os.path.isfile(inner):
                    raise FwError('firmware_v0.tar.gz not found inside {}'.format(upt_file))
                self.log('[INFO]: Extracting firmware_v0.tar.gz', 'info')
                with tarfile.open(inner, 'r:*') as tar:
                    safe_extract_tar(tar, pdir)
            else:
                self.log('[INFO]: Extracting {} file'.format(upt_file), 'info')
                with zipfile.ZipFile(src) as z:
                    z.extractall(path=pdir)
        except (zipfile.BadZipFile, tarfile.TarError) as e:
            raise FwError('Can\'t extract {}: {}'.format(upt_file, e))

        nand_dir = os.path.join(pdir, 'recovery-update', 'nand')
        if not os.path.isdir(nand_dir):
            raise FwError('recovery-update/nand not found inside {}'.format(upt_file))
        indices = self._list_update_zips(nand_dir)

        self.log('[INFO]: Extracting update.xml file from /recovery-update to /ubi', 'info')
        with zipfile.ZipFile(os.path.join(nand_dir, 'update000.zip')) as z:
            try:
                member = z.open('update000/update.xml')
            except KeyError:
                raise FwError('update000/update.xml not found in update000.zip')
            with member, open(os.path.join(ubi_dir, 'update.xml'), 'wb') as out:
                shutil.copyfileobj(member, out)

        self.log('[INFO]: Extracting {}system.ubi_### parts files from /recovery-update to /ubi:'.format(prefix), 'info')
        k = 1
        for i in indices:
            if i == 0:
                continue
            with zipfile.ZipFile(os.path.join(nand_dir, 'update{:03d}.zip'.format(i))) as z:
                member_name = 'update{:03d}/{}system.ubi_{:03d}'.format(i, prefix, k)
                if member_name in z.namelist():
                    dst = os.path.join(ubi_dir, '{}system.ubi_{:03d}'.format(prefix, k))
                    self.log(dst, 'ok')
                    with z.open(member_name) as s, open(dst, 'wb') as d:
                        shutil.copyfileobj(s, d)
                    k += 1
        parts = k - 1
        if parts == 0:
            raise FwError('No {}system.ubi_### parts found in the update files'.format(prefix))

        xml_text = read_text(os.path.join(ubi_dir, 'update.xml'))
        m = re.search(r'<image><name type="opaque">' + re.escape(prefix) + r'system\.ubi</name>.*?'
                      r'<chunkcount type="integer">([0-9]+)</chunkcount>', xml_text, re.DOTALL)
        if m and int(m.group(1)) != parts:
            self.log('[WARNING]: update.xml says {} parts, but {} were found'.format(m.group(1), parts), 'warn')

        ubi_name = '{}system.ubi'.format(prefix)
        self.log('[INFO]: Concatenate all {0}system.ubi_* files to {0}system.ubi'.format(prefix), 'info')
        with open(os.path.join(pdir, ubi_name), 'wb') as out:
            for n in range(1, parts + 1):
                with open(os.path.join(ubi_dir, '{}system.ubi_{:03d}'.format(prefix, n)), 'rb') as part:
                    shutil.copyfileobj(part, out)

        self._extract_ubifs(os.path.join(pdir, ubi_name), os.path.join(folder, 'system'), ubi_name)
        self._rename_original(folder, upt_file)

    # ---- optimize ----------------------------------------------------------

    def optimize(self, player, path_to_fw):
        '''
        Optimize binary (strip) and *.png files in system folder

        Make sure the OptiPNG and GNU toolchain for the MIPS architecture have been installed:
        # sudo apt-get install optipng
        # sudo apt-get install gcc-mipsel-linux-gnu
        '''
        self.log(self.optimize.__doc__, 'gray')
        system_dir = os.path.join(path_to_fw, 'system')
        if not os.path.isdir(system_dir):
            raise FwError('Can\'t find system folder...')
        optipng = shutil.which('optipng')
        strip = shutil.which('mipsel-linux-gnu-strip')
        missing = [n for n, p in (('optipng', optipng), ('mipsel-linux-gnu-strip', strip)) if not p]
        if missing:
            raise FwError('Not found: {}. Nothing was changed. Install: # sudo apt-get install optipng '
                          'gcc-mipsel-linux-gnu'.format(', '.join(missing)))

        size_before = dir_size(system_dir)
        pngs, elfs, skipped = [], [], 0
        for root, _, files in os.walk(system_dir):
            for name in sorted(files):
                full = os.path.join(root, name)
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                if name.lower().endswith('.png') and is_png(full):
                    pngs.append(full)
                info = elf_info(full)
                if info is None:
                    continue
                e_type, e_machine, little = info
                # only executables / shared objects for MIPS little-endian; kernel modules (ET_REL) are left alone
                if little and e_machine == 8 and e_type in (2, 3):
                    elfs.append(full)
                else:
                    skipped += 1

        self.log('[INFO]: Start optimizing all *.png files ({})'.format(len(pngs)), 'info')
        failed = 0
        for i in range(0, len(pngs), 50):
            rc, out = run_tool([optipng, '-o2', '-strip', 'all', '-force'] + pngs[i:i + 50])
            if rc != 0:
                failed += 1
                self.log('[WARNING]: optipng reported problems:\n{}'.format(out[-600:]), 'warn')

        self.log('[INFO]: Start striping all binary files ({})'.format(len(elfs)), 'info')
        strip_failed = 0
        for full in elfs:
            rc, out = run_tool([strip, '--strip-unneeded', full])
            if rc != 0:
                strip_failed += 1
                self.log('[WARNING]: strip failed for {}: {}'.format(full, out.strip()[-300:]), 'warn')
        if skipped:
            self.log('[INFO]: {} ELF files (non-MIPS or kernel modules) were not touched'.format(skipped), 'gray')

        size_after = dir_size(system_dir)
        self.log('[INFO]: Size of /system: {} -> {} bytes (saved {})'.format(size_before, size_after,
                                                                          size_before - size_after), 'info')
        if failed or strip_failed:
            self.log('[WARNING]: Optimization finished with problems (see above).', 'warn')
        else:
            self.log('[INFO]: Optimization finished. Done!', 'info')

    # ---- repack ------------------------------------------------------------

    def repack(self, player, path_to_fw):
        '''
        Repack system folder to *.upt or *.bin firmware update file.

        Make sure the MTD Utilities has been installed:
        # sudo apt install mtd-utils
        '''
        self.log(self.repack.__doc__, 'gray')
        if player in UPT_PLAYERS:
            self._repack_iso(player, path_to_fw)
        else:
            self._repack_nand(player, path_to_fw)
        self.log('[INFO]: Firmware repacked. Done!', 'info')

    def _create_upt(self, pycdlib, pdir, out_path):
        iso = pycdlib.PyCdlib()
        iso.new()
        tmp = out_path + '.tmp'
        try:
            for name in sorted(os.listdir(pdir)):
                full = os.path.join(pdir, name)
                if name.startswith('.') or not os.path.isfile(full):
                    self.log('[WARNING]: Skipped (not a regular firmware file): {}'.format(full), 'warn')
                    continue
                self.log(full, 'ok')
                try:
                    iso.add_file(full, '/{};1'.format(name))
                except Exception as e:
                    raise FwError('Can\'t add {} to the ISO image ({}). Remove foreign files from {}'.format(name, e, pdir))
            iso.write(tmp)
            os.replace(tmp, out_path)  # the output appears only when it is complete
        finally:
            try:
                iso.close()
            except Exception:
                pass
            if os.path.lexists(tmp):
                os.remove(tmp)

    def _repack_iso(self, player, folder):
        pycdlib = self._need_pycdlib()
        pdir = os.path.join(folder, player)
        system_dir = os.path.join(folder, 'system')
        if not os.path.isdir(system_dir) or not os.path.isdir(pdir):
            raise FwError('Folders /system and /{} not found in {}. Unpack the firmware first.'.format(player, folder))
        update_txt = os.path.join(pdir, 'UPDATE.TXT')
        if not os.path.isfile(update_txt):
            raise FwError('Can\'t find UPDATE.TXT file in {}'.format(pdir))
        if find_rootfs_md5(read_text(update_txt)) is None:
            raise FwError('UPDATE.TXT: can\'t find the md5 of rootfs')
        version_txt = os.path.join(pdir, 'VERSION.TXT')
        if player == 'r3' and not os.path.isfile(version_txt):
            raise FwError('Can\'t find VERSION.TXT file in {}'.format(pdir))
        self._warn_not_root()

        upt_file = source_file_name(player)
        ubi_path = os.path.join(pdir, 'SYSTEM.UBI')

        self.log('[INFO]: Packing /system folder to SYSTEM.UBI file', 'info')
        self._mkfs_ubifs(system_dir, ubi_path, max_leb_count(player))
        md5_sum = md5_file(ubi_path)
        self.log('[INFO]: MD5 = {}'.format(md5_sum), 'info')

        self.log('[INFO]: Edit MD5 in UPDATE.TXT file', 'info')
        update_text = read_text(update_txt)
        span = find_rootfs_md5(update_text)
        self.log('[INFO]: rootfs md5: {} -> {}'.format(update_text[span[0]:span[1]], md5_sum), 'gray')
        update_text = replace_span(update_text, span, md5_sum)  # only the one value, not every equal string
        write_text(update_txt, update_text)
        self.log(update_text, 'ok')

        if player == 'r3':
            self.log('[INFO]: Change version of firmware to International', 'info')
            version_text = read_text(version_txt).replace('r3_cn', 'r3')
            write_text(version_txt, version_text)
            self.log(version_text, 'ok')

            self.log('[INFO]: Packing firmware update files to {}'.format(upt_file), 'info')
            self._create_upt(pycdlib, pdir, os.path.join(folder, upt_file))

            self.log('[INFO]: Change version of firmware to China', 'info')
            version_text = read_text(version_txt).replace('r3', 'r3_cn')
            write_text(version_txt, version_text)
            self.log(version_text, 'ok')

            upt_file = '{}_cn.upt'.format(upt_file.split('.')[0])
        self.log('[INFO]: Packing firmware update files to {}'.format(upt_file), 'info')
        self._create_upt(pycdlib, pdir, os.path.join(folder, upt_file))

    def _repack_nand(self, player, folder):
        prefix = '' if player in NO_PREFIX_PLAYERS else player
        upt_file = source_file_name(player)
        pdir = os.path.join(folder, player)
        system_dir = os.path.join(folder, 'system')
        if not os.path.isdir(system_dir) or not os.path.isdir(pdir):
            raise FwError('Folders /system and /{} not found in {}. Unpack the firmware first.'.format(player, folder))

        xml_src = os.path.join(pdir, 'ubi', 'update.xml')
        rec_dir = os.path.join(pdir, 'recovery-update')
        nand_src = os.path.join(rec_dir, 'nand')
        info_path = os.path.join(pdir, 'firmware_v0.info')
        for required in (xml_src, ):
            if not os.path.isfile(required):
                raise FwError('Can\'t find {}. Unpack the firmware first.'.format(required))
        if not os.path.isdir(nand_src):
            raise FwError('Can\'t find {}. Unpack the firmware first.'.format(nand_src))
        if player in TAR_PLAYERS:
            if not os.path.isfile(info_path):
                raise FwError('Can\'t find {}'.format(info_path))
            if _MD5_32.search(read_text(info_path)) is None:
                raise FwError('firmware_v0.info: can\'t find the md5 value')
        indices = self._list_update_zips(nand_src)
        edit_update_xml(read_text(xml_src), prefix, 0, 0)  # dry run: fail now, not after the work is done
        with zipfile.ZipFile(os.path.join(nand_src, 'update000.zip')) as z:
            if 'update000/update.xml' not in z.namelist():
                raise FwError('update000/update.xml not found in update000.zip')

        # which original update###.zip carries which part
        slots = []
        k = 1
        for i in indices:
            if i == 0:
                continue
            with zipfile.ZipFile(os.path.join(nand_src, 'update{:03d}.zip'.format(i))) as z:
                if 'update{:03d}/{}system.ubi_{:03d}'.format(i, prefix, k) in z.namelist():
                    slots.append((i, k))
                    k += 1
        if not slots:
            raise FwError('No {}system.ubi_### parts found in {}'.format(prefix, nand_src))
        self._warn_not_root()

        tmp_ubi = os.path.join(pdir, 'ubi_temp')
        tmp_rec = os.path.join(pdir, 'recovery-update_temp')
        for stale in (tmp_ubi, tmp_rec):
            remove_path(stale)  # leftovers of an aborted run are only temporary data
        ubi_name = '{}system.ubi'.format(prefix)
        ubi_path = os.path.join(pdir, ubi_name)

        try:
            os.mkdir(tmp_ubi)
            shutil.copyfile(xml_src, os.path.join(tmp_ubi, 'update.xml'))

            self.log('[INFO]: Packing /system folder to {} file'.format(ubi_name), 'info')
            self._mkfs_ubifs(system_dir, ubi_path, max_leb_count(player))

            update_size = os.path.getsize(ubi_path)
            new_parts = -(-update_size // PART_SIZE)
            if new_parts > len(slots):
                raise FwError('The new image needs {} parts, but the firmware has room for only {}. '
                              'Make /system smaller (Optimizing mode, remove files). Nothing was packed.'
                              .format(new_parts, len(slots)))

            self.log('[INFO]: Split {0}system.ubi into {0}system.ubi_* files to /ubi_temp folder'.format(prefix), 'info')
            with open(ubi_path, 'rb') as src:
                for n in range(1, new_parts + 1):
                    with open(os.path.join(tmp_ubi, '{}system.ubi_{:03d}'.format(prefix, n)), 'wb') as part:
                        part.write(src.read(PART_SIZE))
            md5_sum = md5_file(ubi_path)
            self.log('[INFO]: MD5 = {}'.format(md5_sum), 'info')
            self.log('[INFO]: Size of UBI file = {} bytes'.format(update_size), 'info')
            self.log('[INFO]: Number of UBI parts = {}'.format(new_parts), 'info')

            self.log('[INFO]: Edit size of {}system.ubi and number of parts in update.xml file'.format(prefix), 'info')
            xml_text, old_size, old_chunks = edit_update_xml(read_text(os.path.join(tmp_ubi, 'update.xml')),
                                                             prefix, update_size, new_parts)
            self.log('[INFO]: size {} -> {}, chunkcount {} -> {}'.format(old_size, update_size, old_chunks, new_parts), 'gray')
            write_text(os.path.join(tmp_ubi, 'update.xml'), xml_text)

            shutil.copytree(rec_dir, tmp_rec)
            nand_tmp = os.path.join(tmp_rec, 'nand')
            work = os.path.join(nand_tmp, 'update')

            self.log('[INFO]: Updating update###.zip parts files:', 'info')
            for i, k in slots:
                zpath = os.path.join(nand_tmp, 'update{:03d}.zip'.format(i))
                part_name = '{}system.ubi_{:03d}'.format(prefix, k)
                if k <= new_parts:
                    self.log(zpath, 'ok')
                    remove_path(work)
                    with zipfile.ZipFile(zpath, 'r') as z:
                        z.extractall(work)
                    shutil.copyfile(os.path.join(tmp_ubi, part_name),
                                    os.path.join(work, 'update{:03d}'.format(i), part_name))
                    shutil.make_archive(zpath[:-len('.zip')], 'zip', work)
                    shutil.rmtree(work)
                else:  # the image became smaller: this part does not exist any more
                    with zipfile.ZipFile(zpath, 'r') as z:
                        extra = [n for n in z.namelist() if not n.endswith('/') and not n.endswith(part_name)]
                    if extra:
                        self.log('[WARNING]: {} also contained other files and is removed completely: {}'
                                 .format(os.path.basename(zpath), ', '.join(extra)), 'warn')
                    os.remove(zpath)

            self.log('[INFO]: Change update.xml file', 'info')
            z0 = os.path.join(nand_tmp, 'update000.zip')
            remove_path(work)
            with zipfile.ZipFile(z0, 'r') as z:
                z.extractall(work)
            shutil.copyfile(os.path.join(tmp_ubi, 'update.xml'), os.path.join(work, 'update000', 'update.xml'))
            shutil.make_archive(z0[:-len('.zip')], 'zip', work)
            shutil.rmtree(work)

            out_path = os.path.join(folder, upt_file)
            if player in TAR_PLAYERS:
                self.log('[INFO]: Edit MD5 in firmware_v0.info file', 'info')
                info_text = read_text(info_path)
                m = _MD5_32.search(info_text)
                write_text(info_path, replace_span(info_text, m.span(1), md5_sum))

                inner = os.path.join(pdir, 'firmware_v0.tar.gz')
                gz = False
                if os.path.isfile(inner):
                    with open(inner, 'rb') as f:
                        gz = f.read(2) == b'\x1f\x8b'  # keep the compression of the original
                self.log('[INFO]: Packing /recovery-update_temp folder to firmware_v0.tar.gz', 'info')
                with tarfile.open(inner + '.tmp', 'w:gz' if gz else 'w', format=tarfile.GNU_FORMAT) as tar:
                    tar.add(tmp_rec, arcname='recovery-update', filter=_root_owner)
                os.replace(inner + '.tmp', inner)

                self.log('[INFO]: Packing firmware update files to {}'.format(upt_file), 'info')
                with tarfile.open(out_path + '.tmp', 'w', format=tarfile.GNU_FORMAT) as tar:
                    tar.add(info_path, arcname='firmware_v0.info', filter=_root_owner)
                    tar.add(inner, arcname='firmware_v0.tar.gz', filter=_root_owner)
                os.replace(out_path + '.tmp', out_path)
            else:
                self.log('[INFO]: Packing firmware update files to {}'.format(upt_file), 'info')
                with zipfile.ZipFile(out_path + '.tmp', 'w', zipfile.ZIP_DEFLATED) as z:
                    for dirpath, dirnames, files in os.walk(tmp_rec):
                        dirnames.sort()
                        for filename in sorted(files):
                            full = os.path.join(dirpath, filename)
                            rel = os.path.relpath(full, tmp_rec).replace(os.sep, '/')
                            z.write(full, arcname='recovery-update/' + rel)
                os.replace(out_path + '.tmp', out_path)
        finally:
            self.log('[INFO]: Delete temporary folders', 'info')
            for tmp in (tmp_rec, tmp_ubi):
                remove_path(tmp)
            for leftover in (os.path.join(pdir, 'firmware_v0.tar.gz.tmp'),
                             os.path.join(folder, upt_file + '.tmp')):
                remove_path(leftover)

        self.log('[ATTENTION]: The created firmware file is not signed and may cause the player failure!', 'error')


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------

if HAVE_QT:

    class Ui_Form(object):

        def setupUi(self, Form):
            Form.setObjectName("Form")
            Form.resize(500, 500)

            self.verticalLayout = QtWidgets.QVBoxLayout(Form)
            self.verticalLayout.setObjectName("verticalLayout")

            self.horizontalLayout_1 = QtWidgets.QHBoxLayout()
            self.mode = QtWidgets.QLabel(Form)
            self.mode.setMinimumSize(QtCore.QSize(100, 0))
            self.modeComboBox = QtWidgets.QComboBox(Form)
            self.modeComboBox.setObjectName("modeComboBox")
            self.modeComboBox.addItems(list(MODES.keys()))
            self.horizontalLayout_1.addWidget(self.mode)
            self.horizontalLayout_1.addWidget(self.modeComboBox)
            self.horizontalLayout_1.setAlignment(QtCore.Qt.AlignLeft)
            self.verticalLayout.addLayout(self.horizontalLayout_1)

            self.horizontalLayout_2 = QtWidgets.QHBoxLayout()
            self.playerLabel = QtWidgets.QLabel(Form)
            self.playerLabel.setMinimumSize(QtCore.QSize(100, 0))
            self.playerComboBox = QtWidgets.QComboBox(Form)
            self.playerComboBox.setObjectName("playerComboBox")
            self.playerComboBox.addItems(sorted(PLAYERS.keys()))
            self.horizontalLayout_2.addWidget(self.playerLabel)
            self.horizontalLayout_2.addWidget(self.playerComboBox)
            self.horizontalLayout_2.setAlignment(QtCore.Qt.AlignLeft)
            self.verticalLayout.addLayout(self.horizontalLayout_2)

            self.horizontalLayout_3 = QtWidgets.QHBoxLayout()
            self.pathToFW = QtWidgets.QLabel(Form)
            self.pathToFW.setMinimumSize(QtCore.QSize(100, 0))
            self.pathToFWFolder = QtWidgets.QLineEdit(Form)
            self.pathToFWFolder.setObjectName("pathToFWFolder")
            self.pathToFWFolder.setPlaceholderText('Path to FW file or to the folder with it')
            self.pushButtonFile = QtWidgets.QPushButton(Form)
            self.pushButtonFolder = QtWidgets.QPushButton(Form)
            self.horizontalLayout_3.addWidget(self.pathToFW)
            self.horizontalLayout_3.addWidget(self.pathToFWFolder)
            self.horizontalLayout_3.addWidget(self.pushButtonFile)
            self.horizontalLayout_3.addWidget(self.pushButtonFolder)
            self.verticalLayout.addLayout(self.horizontalLayout_3)

            self.textBrowser = QtWidgets.QTextBrowser(Form)
            self.textBrowser.setObjectName("textBrowser")
            self.verticalLayout.addWidget(self.textBrowser)

            self.horizontalLayout_4 = QtWidgets.QHBoxLayout()
            self.horizontalLayout_4.addItem(QtWidgets.QSpacerItem(
                0, 20, QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Minimum))
            self.pushButtonInfo = QtWidgets.QPushButton(Form)
            self.pushButtonStart = QtWidgets.QPushButton(Form)
            self.pushButtonClear = QtWidgets.QPushButton(Form)
            self.horizontalLayout_4.addWidget(self.pushButtonInfo)
            self.horizontalLayout_4.addWidget(self.pushButtonStart)
            self.horizontalLayout_4.addWidget(self.pushButtonClear)
            self.horizontalLayout_4.addItem(QtWidgets.QSpacerItem(  # a separate item: one item can't be added twice
                0, 20, QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Minimum))
            self.verticalLayout.addLayout(self.horizontalLayout_4)

            self.retranslateUi(Form)

        def retranslateUi(self, Form):
            Form.setWindowTitle("FW Tool")
            self.mode.setText("Mode:")
            self.playerLabel.setText("Player:")
            self.pathToFW.setText("Path to FW:")
            self.pathToFWFolder.setText(PATH_TO_FW)
            self.pushButtonFile.setText("File...")
            self.pushButtonFolder.setText("Folder...")
            self.pushButtonInfo.setText("Info")
            self.pushButtonStart.setText("Start")
            self.pushButtonClear.setText("Clear")

    class BrowserHandler(QtCore.QObject):
        """Lives in the worker thread. Never touches widgets."""

        newTextAndColor = QtCore.pyqtSignal(str, object)
        finished = QtCore.pyqtSignal()

        def __init__(self):
            super().__init__()
            self.tool = FirmwareTool(self._emit)

        def _emit(self, text, level):
            self.newTextAndColor.emit(text, QColor(*LEVEL_COLORS.get(level, GRAY)))

        @QtCore.pyqtSlot()
        def info(self):
            for line in INFO_LINES:
                self._emit(line, 'gray')

        @QtCore.pyqtSlot(str, str, str)
        def run(self, mode, player, path):
            try:
                self.tool.execute(mode, player, path)
            except BaseException:  # an exception escaping a slot would abort the whole application
                self._emit(traceback.format_exc(), 'error')
            finally:
                self.finished.emit()

    class MyWindow(QtWidgets.QWidget):

        startRequested = QtCore.pyqtSignal(str, str, str)

        def __init__(self, parent=None):
            super().__init__()
            self.ui = Ui_Form()
            self.ui.setupUi(self)
            self.busy = False

            self.thread = QtCore.QThread()
            self.browserHandler = BrowserHandler()
            self.browserHandler.moveToThread(self.thread)
            self.browserHandler.newTextAndColor.connect(self.addNewTextAndColor)
            self.browserHandler.finished.connect(self.operationFinished)
            self.startRequested.connect(self.browserHandler.run)

            self.ui.pushButtonInfo.clicked.connect(self.browserHandler.info)
            self.ui.pushButtonStart.clicked.connect(self.startOperation)
            self.ui.pushButtonClear.clicked.connect(self.clearBrowser)
            self.ui.pushButtonFile.clicked.connect(self.browseFile)
            self.ui.pushButtonFolder.clicked.connect(self.browseFolder)

            self.thread.start()

        def _start_dir(self):
            text = os.path.expanduser(self.ui.pathToFWFolder.text().strip().strip('"').strip("'"))
            if os.path.isfile(text):
                return os.path.dirname(text)
            if os.path.isdir(text):
                return text
            return os.path.expanduser('~')

        @QtCore.pyqtSlot()
        def browseFile(self):
            name, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, 'Select firmware file', self._start_dir(),
                'Firmware (*.upt *.bin *.fw *.zip);;All files (*)')
            if name:
                self.ui.pathToFWFolder.setText(name)

        @QtCore.pyqtSlot()
        def browseFolder(self):
            name = QtWidgets.QFileDialog.getExistingDirectory(self, 'Select folder with firmware', self._start_dir())
            if name:
                self.ui.pathToFWFolder.setText(name)

        def _set_busy(self, busy):
            self.busy = busy
            for w in (self.ui.pushButtonStart, self.ui.modeComboBox, self.ui.playerComboBox,
                      self.ui.pathToFWFolder, self.ui.pushButtonFile, self.ui.pushButtonFolder):
                w.setEnabled(not busy)

        @QtCore.pyqtSlot()
        def startOperation(self):
            if self.busy:
                return
            mode = MODES[self.ui.modeComboBox.currentText()]
            player = PLAYERS[self.ui.playerComboBox.currentText()]
            path = self.ui.pathToFWFolder.text()
            self._set_busy(True)  # no second click can start a parallel/duplicate operation
            self.startRequested.emit(mode, player, path)

        @QtCore.pyqtSlot()
        def operationFinished(self):
            self._set_busy(False)

        @QtCore.pyqtSlot(str, object)
        def addNewTextAndColor(self, string, color):
            fmt = QtGui.QTextCharFormat()
            fmt.setForeground(color)
            cursor = self.ui.textBrowser.textCursor()
            cursor.movePosition(QtGui.QTextCursor.End)
            cursor.insertText(string + '\n', fmt)  # plain text: <tags> in files are not interpreted as HTML
            self.ui.textBrowser.moveCursor(QtGui.QTextCursor.End)

        @QtCore.pyqtSlot()
        def clearBrowser(self):
            self.ui.textBrowser.clear()

        def closeEvent(self, event):
            if self.busy:
                QtWidgets.QMessageBox.warning(self, 'FW Tool', 'An operation is running. '
                                              'Wait until it is finished, closing now could corrupt the files.')
                event.ignore()
                return
            self.thread.quit()
            self.thread.wait()
            event.accept()


if __name__ == '__main__':
    if not HAVE_QT:
        sys.stderr.write('Error: {}\nInstall PyQt5: pip3 install PyQt5\n'.format(QT_IMPORT_ERROR))
        sys.exit(1)
    app = QtWidgets.QApplication(sys.argv)
    window = MyWindow()
    window.show()
    sys.exit(app.exec_())

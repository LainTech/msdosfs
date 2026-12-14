"""Exercise the active macOS FSKit FAT module on a disposable FAT32 image."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata


def norm(name):
    return unicodedata.normalize("NFC", name).casefold()


def checksum(alias):
    value = 0
    for byte in alias:
        value = (((value & 1) << 7) + (value >> 1) + byte) & 255
    return value


class Image:
    """Read raw directory slots only while the generated image is detached."""

    def __init__(self, stream):
        self.stream = stream
        boot = stream.read(512)
        sector = struct.unpack_from('<H', boot, 11)[0]
        if (boot[510:] != b'\x55\xaa' or sector != 512 or boot[13] != 32
                or struct.unpack_from('<I', boot, 67)[0] != 0x19A471ED):
            raise ValueError("Unexpected test image")
        self.cluster_size = sector * boot[13]
        self.fat = sector * struct.unpack_from('<H', boot, 14)[0]
        self.data = self.fat + sector * boot[16] * struct.unpack_from('<I', boot, 36)[0]
        self.root = struct.unpack_from('<I', boot, 44)[0]

    def entries(self, cluster):
        seen = set()
        parts = []
        while cluster < 0x0FFFFFF8:
            if cluster < 2 or cluster in seen or len(seen) >= 128:
                raise ValueError("Invalid directory chain")
            seen.add(cluster)
            offset = self.data + (cluster - 2) * self.cluster_size
            self.stream.seek(offset)
            block = self.stream.read(self.cluster_size)
            if len(block) != self.cluster_size:
                raise ValueError("Incomplete directory block")
            for pos in range(0, len(block), 32):
                row = block[pos:pos + 32]
                if row[0] == 0:
                    if parts:
                        raise ValueError("Orphan LFN slots")
                    return
                if row[0] == 0xE5:
                    parts.clear()
                    continue
                if row[11] == 15:
                    parts.append(row)
                    continue
                alias = row[:11]
                if parts:
                    raw = b''.join(p[1:11]+p[14:26]+p[28:32] for p in reversed(parts))
                    name = raw.decode('utf-16le').split('\0')[0]
                    valid = all(p[0] == (len(parts)-i | (64 if i == 0 else 0))
                                and p[13] == checksum(alias) for i, p in enumerate(parts))
                else:
                    base = row[:8].rstrip().decode('cp437')
                    ext = row[8:11].rstrip().decode('cp437')
                    name = (base.lower() if row[12] & 8 else base)
                    if ext:
                        name += '.' + (ext.lower() if row[12] & 16 else ext)
                    valid = None
                if not row[11] & 8 and name not in ('.', '..'):
                    head = struct.unpack_from('<H', row, 20)[0] << 16 | struct.unpack_from('<H', row, 26)[0]
                    yield name, alias, valid, head
                parts.clear()
            self.stream.seek(self.fat + 4 * cluster)
            cluster = struct.unpack('<I', self.stream.read(4))[0] & 0x0FFFFFFF
        if parts:
            raise ValueError("Unterminated LFN chain")


@contextmanager
def mounted(image, mount):
    try:
        subprocess.run(['hdiutil', 'attach', '-imagekey', 'diskimage-class=CRawDiskImage',
                        '-mountpoint', mount, '-nobrowse', image], check=True)
        if not mount.is_mount():
            raise RuntimeError("Image is not mounted")
        lines = subprocess.check_output(['/sbin/mount'], text=True).splitlines()
        line = next(line for line in lines if f' on {mount} (' in line)
        print(line, flush=True)
        if 'fskit' not in line or 'msdos' not in line:
            raise RuntimeError("Expected FSKit FAT")
        yield
    finally:
        if mount.is_mount():
            subprocess.run(['hdiutil', 'detach', mount], check=True)


def inspect(image, expected):
    problems = 0
    with image.open('rb') as stream:
        fat = Image(stream)
        folders = {norm(n): c for n, _, _, c in fat.entries(fat.root)}
        for group, files in expected.items():
            entries = list(fat.entries(folders[group]))
            aliases = {alias for _, alias, _, _ in entries}
            duplicates = len(entries) - len(aliases)
            invalid = sum(valid is False for _, _, valid, _ in entries)
            names = [unicodedata.normalize('NFC', name) for name, _, _, _ in entries]
            missing = sum(names.count(name) != 1 for name in files)
            print(group, 'duplicate aliases', duplicates, 'invalid LFN', invalid,
                  'missing or repeated names', missing, 'sidecars',
                  sum(n.startswith('._') for n in names))
            problems += duplicates + invalid + missing
    return problems


def verify(mount, expected):
    for group, files in expected.items():
        for name, data in files.items():
            if (mount / group / name).read_bytes() != data:
                raise RuntimeError(f'Payload mismatch: {group}/{name}')
    print('All payloads matched after remount', flush=True)


def run(work):
    image = work / 'test.img'
    mount = work / 'mounted'
    mount.mkdir()
    subprocess.run(['mformat', '-i', image, '-C', '-T', '4194304', '-c', '32',
                    '-F', '-N', '0x19A471ED', '-v', 'PBALIAS', '::'], check=True)
    first, second = 'Тестовый А.Б._Примеры ввода.epub', 'Код Б._Испытание.epub'
    expected = {
        'fresh': {first: b'A' * 571535, second: b'B' * 935992},
        'parallel': {f'abcdefgh{i:03}.epub': bytes([i]) * 4097 for i in range(32)},
        'reuse': {'______~3.EPU': b'occupied', '_~999999.EPU': b'limit'},
        'rename': {'FILE~1.TXT': b'case', 'FROM.TXT': b'new', 'TO.TXT': b'old'},
    }

    def write(pair):
        name, data = pair
        with (folder / name).open('xb') as f:
            f.write(data)

    with mounted(image, mount):
        for group, files in expected.items():
            folder = mount / group
            folder.mkdir()
            if group == 'reuse':
                hole = folder / 'temporary name to leave room for deleted slots.txt'
                hole.write_bytes(b'hole')
            with ThreadPoolExecutor(max_workers=8 if group == 'parallel' else 1) as pool:
                list(pool.map(write, files.items()))
            if group == 'reuse':
                hole.unlink()
    problems = inspect(image, expected)
    with mounted(image, mount):
        verify(mount, expected)
        folder = mount / 'reuse'
        for name, data in expected['fresh'].items():
            write((name, data))
            expected['reuse'][name] = data
        folder = mount / 'rename'
        (folder / 'FILE~1.TXT').rename(folder / 'file~1.txt')
        expected['rename']['file~1.txt'] = expected['rename'].pop('FILE~1.TXT')
        (folder / 'FROM.TXT').replace(folder / 'TO.TXT')
        expected['rename']['TO.TXT'] = expected['rename'].pop('FROM.TXT')
    problems += inspect(image, expected)
    with mounted(image, mount):
        verify(mount, expected)
        if (mount / 'rename' / 'FROM.TXT').exists():
            raise RuntimeError('Source still exists after replacement')
        (mount / 'reuse' / first).unlink()
        del expected['reuse'][first]
    with mounted(image, mount):
        verify(mount, expected)
        if (mount / 'reuse' / first).exists():
            raise RuntimeError('Deleted payload still exists')
    return problems + inspect(image, expected)


if __name__ == '__main__':
    work = Path(tempfile.mkdtemp(prefix='fat-alias-')).resolve()
    try:
        sys.exit(int(bool(run(work))))
    finally:
        if not (work / 'mounted').is_mount():
            shutil.rmtree(work)

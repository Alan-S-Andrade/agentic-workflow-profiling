"""Verify that sandbox backing files and image layers are genuinely on tmpfs."""
import ctypes
import json
from pathlib import Path

TMPFS_MAGIC = 0x01021994


def filesystem_type(path):
    buffer = ctypes.create_string_buffer(256)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.statfs(str(Path(path).resolve(strict=True)).encode(), ctypes.byref(buffer)):
        raise OSError(ctypes.get_errno(), f'statfs failed: {path}')
    return ctypes.c_long.from_buffer(buffer).value


def require_tmpfs(path):
    if filesystem_type(path) != TMPFS_MAGIC:
        raise ValueError(f'sandbox backing path is not on DRAM/tmpfs: {path}')


class RamStorageVerifier:
    def __init__(self, root, docker):
        self.root = Path(root).resolve(strict=True)
        self.docker = docker
        require_tmpfs(self.root)
        info = json.loads(docker('info', '--format', '{{json .}}'))
        require_tmpfs(info['DockerRootDir'])
        if Path(info['DockerRootDir']).resolve() != self.root / 'data' or info['Driver'] != 'overlay2':
            raise ValueError('expected the dedicated RAM-only overlay2 Docker daemon')
        swap = next(line for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('SwapTotal:'))
        if int(swap.split()[1]):
            raise ValueError('swap is enabled; DRAM-only storage is not guaranteed')
        self.info = dict(storage_driver=info['Driver'], docker_root=info['DockerRootDir'],
                         backing_filesystem='tmpfs', swap_total_bytes=0)

    def containers(self, identifiers):
        evidence = []
        for row in json.loads(self.docker('inspect', *identifiers)):
            graph = row['GraphDriver']
            if graph['Name'] != 'overlay2':
                raise ValueError('sandbox root is not layered overlay2')
            checked = []
            for key in ('LowerDir', 'UpperDir', 'WorkDir'):
                paths = graph['Data'].get(key, '').split(':')
                if not paths or not all(paths):
                    raise ValueError(f'missing {key} backing evidence')
                for path in paths:
                    require_tmpfs(path)
                    checked.append(path)
            for mount in row['Mounts']:
                if mount.get('Source'):
                    require_tmpfs(mount['Source'])
                    checked.append(mount['Source'])
            for key in ('HostsPath', 'HostnamePath', 'ResolvConfPath', 'LogPath'):
                if row.get(key):
                    path = Path(row[key])
                    require_tmpfs(path if path.exists() else path.parent)
            pid = row['State']['Pid']
            mounts = Path(f'/proc/{pid}/mountinfo').read_text().splitlines()
            allowed = {'overlay', 'tmpfs', 'proc', 'sysfs', 'cgroup2', 'devpts', 'mqueue', 'devtmpfs'}
            for line in mounts:
                left, right = line.split(' - ', 1)
                kind = right.split()[0]
                if kind not in allowed:
                    raise ValueError(f'non-DRAM filesystem mounted in sandbox: {left.split()[4]} ({kind})')
            evidence.append(dict(container_id=row['Id'], checked_backing_paths=checked,
                                 mount_filesystems=sorted({line.split(' - ',1)[1].split()[0] for line in mounts})))
        return evidence

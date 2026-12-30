"""Convert one disk image on a Proxmox node. Runs ON THE NODE, not in Depl0y.

disk_convert.py sends this file's text to `python3 -I -c` over SSH, so it uses only the
standard library and never imports `app`. It does one thing: read one image inside one
storage and write one new image inside another. It is not a way to run commands.

Every check is made on an open file descriptor, and qemu-img is given that same
descriptor, so a path swapped after the check changes nothing. The result is written to a
hidden temporary file and gets its name only when it is complete, without ever replacing
an existing file. The source is opened read-only.

stdin is a lifeline: when it closes (cancelled, connection lost, Depl0y stopped) the
conversion stops and the temporary file is removed.

Output is one JSON object per line: progress, then either done or error with a fixed code.
"""
import argparse
import json
import os
import re
import select
import signal
import stat
import subprocess  # nosec B404 - fixed programs and argument lists only, never a shell
import sys
import time

QEMU_IMG = "/usr/bin/qemu-img"
PVESM = "/usr/sbin/pvesm"
TOOL_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
RESERVE = 1 << 30              # leave this much free on the destination
MAX_VIRTUAL_SIZE = 64 << 40


class Refused(Exception):
    """The conversion cannot go on; the argument is one of disk_convert.ERRORS."""


def emit(**event):
    try:
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()
    except OSError:
        raise Refused("cancelled") from None


def tool(argv, timeout, fds=()):
    """(exit code, stdout, stderr) of a helper program."""
    try:
        # Reviewed (B603): argv is QEMU_IMG or PVESM with fixed options
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,  # noqa: S603  # nosec B603
                           errors="replace", timeout=timeout, env=TOOL_ENV, pass_fds=fds, check=False)
    except FileNotFoundError:
        raise Refused("tool_missing") from None
    except subprocess.TimeoutExpired:
        raise Refused("timeout") from None
    return p.returncode, p.stdout, p.stderr


def fd_path(fd):
    return "/proc/self/fd/%d" % fd


def inside(fd, root):
    """True if the object behind `fd` really lives under `root` (symlinks resolved)."""
    return os.readlink(fd_path(fd)).startswith(root.rstrip("/") + "/")


def storage_root(path):
    root = os.path.realpath(path)
    if not os.path.isabs(path) or root == "/" or not os.path.isdir(root):
        raise Refused("storage_unavailable")
    return root


def volume_path(volid):
    """Proxmox's own answer to where a volume is."""
    code, out, _ = tool([PVESM, "path", volid], 60)
    path = out.strip()
    if code != 0 or not os.path.isabs(path) or "\n" in path:
        raise Refused("storage_unavailable")
    return path


def open_source(path, root):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise Refused("source_missing") from None
    except OSError:
        raise Refused("source_not_file") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise Refused("source_not_file")
    if not inside(fd, root):
        raise Refused("source_outside_storage")
    return fd


def inspect_source(fd, fmt):
    """Virtual size of the image. Refuses images that point at other files: a crafted
    backing file or extent would copy any file on the node into the result."""
    src = fd_path(fd)
    code, out, err = tool([QEMU_IMG, "info", "--output=json", "-f", fmt, src], 120, (fd,))
    if code != 0:
        raise Refused("source_in_use" if "lock" in err else "source_invalid")
    try:
        info = json.loads(out)
        size = int(info["virtual-size"])
        data = (info.get("format-specific") or {}).get("data") or {}
        extents = data.get("extents") or []
        names = [e.get("filename") for e in extents]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused("source_invalid") from None
    if (info.get("backing-filename") or info.get("full-backing-filename") or data.get("data-file")
            or info.get("encrypted") or (fmt == "vmdk" and names != [src])):
        raise Refused("source_external")
    if not 0 < size <= MAX_VIRTUAL_SIZE:
        raise Refused("source_invalid")
    return size


def space_needed(fd, source_format, target_format, virtual_size):
    code, out, _ = tool([QEMU_IMG, "measure", "--output=json", "-f", source_format, "-O", target_format,
                         fd_path(fd)], 600, (fd,))
    try:
        return int(json.loads(out)["required"]) if code == 0 else virtual_size
    except (ValueError, KeyError, TypeError):
        return virtual_size


def open_target_dir(path, root):
    try:
        os.mkdir(path, 0o755)      # Proxmox creates its content folders on first use
    except OSError:
        pass                       # it exists, or opening it fails with the reason
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        raise Refused("target_unavailable") from None
    if not inside(fd, root):
        raise Refused("target_outside_storage")
    return fd


def exists(name, dir_fd):
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def convert(src_fd, dst_fd, args, deadline):
    argv = [QEMU_IMG, "convert", "-p", "-f", args.source_format, "-O", args.target_format,
            fd_path(src_fd), fd_path(dst_fd)]
    # Reviewed (B603): fixed options; formats come from argparse choices, files are descriptors
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,  # noqa: S603  # nosec B603
                            stderr=subprocess.STDOUT, env=TOOL_ENV, pass_fds=(src_fd, dst_fd), start_new_session=True)
    tail, shown = b"", -1
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise Refused("timeout")
            ready = select.select([proc.stdout, 0], [], [], min(left, 5))[0]
            if 0 in ready and not os.read(0, 4096):
                raise Refused("cancelled")
            if proc.stdout not in ready:
                continue
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            tail = (tail + chunk)[-2048:]
            seen = re.findall(rb"\((\d{1,3})(?:\.\d+)?/100%\)", tail)
            if seen and int(seen[-1]) > shown:
                shown = int(seen[-1])
                emit(event="progress", percent=min(shown, 100))
        if proc.wait(timeout=60) != 0:
            raise Refused("no_space" if b"No space left" in tail else
                          "source_in_use" if b"lock" in tail else "convert_failed")
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


def publish(temp, name, dir_fd):
    """Give the finished file its name; fail if the name is taken."""
    try:
        os.link(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
        return
    except FileExistsError:
        raise Refused("target_exists") from None
    except OSError:
        pass                       # no hard links here (CIFS): reserve the name, then rename over it
    try:
        os.close(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd))
    except FileExistsError:
        raise Refused("target_exists") from None
    os.rename(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)


def write_target(src_fd, dir_fd, args, deadline):
    temp = ".depl0y-convert-%s.partial" % args.job
    try:
        dst_fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                         dir_fd=dir_fd)
    except OSError:
        raise Refused("target_unavailable") from None
    try:
        try:
            convert(src_fd, dst_fd, args, deadline)
            os.fsync(dst_fd)
            size = os.fstat(dst_fd).st_size
        finally:
            os.close(dst_fd)
        publish(temp, args.target_name, dir_fd)
        return size
    finally:
        try:
            os.unlink(temp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass


def run(args):
    deadline = time.monotonic() + args.timeout
    source_root = storage_root(args.source_root)
    target_root = storage_root(args.target_root)
    source = volume_path(args.source_volid) if args.source_volid else os.path.join(source_root, args.source_file)
    src_fd = open_source(source, source_root)
    virtual_size = inspect_source(src_fd, args.source_format)

    if args.target_volid:
        target_dir, name = os.path.split(volume_path(args.target_volid))
        if name != args.target_name:
            raise Refused("storage_unavailable")
    else:
        target_dir = os.path.join(target_root, args.target_dir)
    dir_fd = open_target_dir(target_dir, target_root)
    if exists(args.target_name, dir_fd):
        raise Refused("target_exists")
    fs = os.fstatvfs(dir_fd)
    if fs.f_bavail * fs.f_frsize < RESERVE + space_needed(src_fd, args.source_format, args.target_format,
                                                         virtual_size):
        raise Refused("no_space")
    size = write_target(src_fd, dir_fd, args, deadline)
    emit(event="done", size=size, virtual_size=virtual_size)


def main():
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("--job", required=True)
    p.add_argument("--timeout", type=int, required=True)
    p.add_argument("--source-root", required=True)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--source-volid")
    source.add_argument("--source-file")
    p.add_argument("--source-format", choices=("qcow2", "raw", "vmdk", "vpc", "vhdx"), required=True)
    p.add_argument("--target-root", required=True)
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("--target-volid")
    target.add_argument("--target-dir")
    p.add_argument("--target-name", required=True)
    p.add_argument("--target-format", choices=("qcow2", "raw"), required=True)
    args = p.parse_args()

    def stop(*_):
        raise Refused("cancelled")
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, stop)
    try:
        run(args)
    except Refused as exc:
        code = str(exc)
    except Exception:
        code = "convert_failed"
    else:
        return 0
    try:
        emit(event="error", code=code)
    except Refused:
        pass
    return 1


if __name__ == "__main__":
    sys.exit(main())

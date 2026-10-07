from __future__ import annotations

import ctypes
import errno
import os
import sys
from collections.abc import Sequence


_PR_SET_NO_NEW_PRIVS = 38
_SCMP_ACT_ALLOW = 0x7FFF0000
_SCMP_ACT_ERRNO = 0x00050000 | errno.EPERM
_BLOCKED_SYSCALLS = (
    b"socket",
    b"socketcall",
    b"connect",
    b"bind",
    b"listen",
    b"accept",
    b"accept4",
    b"sendto",
    b"sendmsg",
    b"sendmmsg",
    b"recvfrom",
    b"recvmsg",
    b"recvmmsg",
    b"shutdown",
    b"getsockname",
    b"getpeername",
    b"setsockopt",
    b"getsockopt",
    b"io_uring_setup",
    b"io_uring_enter",
    b"io_uring_register",
    # The controller kills the complete process group after every command. Do
    # not let an untrusted descendant detach and outlive its disposable scope.
    b"setsid",
    b"setpgid",
    b"unshare",
    b"setns",
)


def install_isolation_filter(*, allow_child_sessions: bool = False) -> None:
    """Install the fail-closed verifier filter inherited across exec."""

    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number))

    seccomp = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_syscall_resolve_name.restype = ctypes.c_int
    seccomp.seccomp_rule_add.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    seccomp.seccomp_rule_add.restype = ctypes.c_int
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_load.restype = ctypes.c_int
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_release.restype = None

    context = seccomp.seccomp_init(_SCMP_ACT_ALLOW)
    if not context:
        raise RuntimeError("Could not initialize the verification seccomp filter.")
    try:
        for name in _BLOCKED_SYSCALLS:
            if allow_child_sessions and name in {b"setsid", b"setpgid"}:
                continue
            syscall_number = seccomp.seccomp_syscall_resolve_name(name)
            if syscall_number < 0:
                continue
            result = seccomp.seccomp_rule_add(context, _SCMP_ACT_ERRNO, syscall_number, 0)
            if result != 0:
                raise OSError(-result, f"Could not block verifier syscall {name.decode('ascii')}.")
        result = seccomp.seccomp_load(context)
        if result != 0:
            raise OSError(-result, "Could not load the verification seccomp filter.")
    finally:
        seccomp.seccomp_release(context)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    allow_child_sessions = arguments[:1] == ["--allow-child-sessions"]
    if allow_child_sessions:
        arguments = arguments[1:]
    if arguments[:1] == ["--"]:
        arguments = arguments[1:]
    if not arguments:
        raise RuntimeError("verification_exec requires a command after --.")
    install_isolation_filter(allow_child_sessions=allow_child_sessions)
    os.execvpe(arguments[0], arguments, os.environ)
    return 127


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"verification_exec: {error}", file=sys.stderr)
        raise SystemExit(126) from error

"""Bounded, isolated lifetime for repeated pure assembler requests.

No operation or input result is cached; a child accepts each original complete
JSON frame and runs the ordinary validator again. Only startup/JIT is shared.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import selectors
import struct
import subprocess
import threading
import time

MAX_FRAME=64*1024*1024
MAX_REQUESTS=16
MAX_BYTES=128*1024*1024
MAX_AGE=45
HANDSHAKE_SECONDS=3
MAGIC=b'RKAS1'

# Restrict reuse to synchronous operations (no routing/network requests).
PURE=frozenset(('assemble','assembleClimb','validateGraph','validate','visualInventory','receipt',
                'withdraw','recomputeAccess','finishGuideAccess','validateFacility','deliveryRulesVersion'))
_current=ContextVar('climb_assembly_session',default=None)


class BootRefused(Exception):
    """No request has been written; safe to use the ordinary one-shot CLI."""


class SessionFailed(Exception):
    def __init__(self,stderr,returncode):
        self.stderr,self.returncode=stderr,returncode


class Child:
    def __init__(self,command):
        self.command=command
        self.started=time.monotonic()
        self.requests=self.bytes=0
        self.stderr_prefix=bytearray()
        self.stderr_tail=bytearray()
        self.process=subprocess.Popen([*command,'--session'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE,bufsize=0)
        for stream in (self.process.stdin,self.process.stdout,self.process.stderr):
            os.set_blocking(stream.fileno(),False)
        try:
            if self.exchange(None,len(MAGIC),HANDSHAKE_SECONDS)!=MAGIC:
                raise BootRefused()
        except (OSError,ValueError,BootRefused,SessionFailed,subprocess.TimeoutExpired):
            self.close()
            raise BootRefused() from None
        except BaseException:
            self.close()
            raise

    def stderr(self):
        return bytes(self.stderr_prefix+self.stderr_tail)

    def note_stderr(self,chunk):
        missing=max(0,4096-len(self.stderr_prefix))
        self.stderr_prefix.extend(chunk[:missing])
        self.stderr_tail.extend(chunk[missing:])
        if len(self.stderr_tail)>4096:
            del self.stderr_tail[:-4096]

    def close(self):
        p=self.process
        if p.poll() is None:
            p.kill()
        try:
            p.wait(timeout=2)
        finally:
            for stream in (p.stdin,p.stdout,p.stderr):
                stream.close()

    def reusable(self,command,size):
        return (self.command==command and self.process.poll() is None and self.requests<MAX_REQUESTS and
                self.bytes+size<=MAX_BYTES and time.monotonic()-self.started<MAX_AGE)

    def exchange(self,data,expected,timeout):
        p=self.process
        remaining=memoryview(data) if data is not None else None
        output=bytearray()
        deadline=time.monotonic()+timeout
        with selectors.DefaultSelector() as selector:
            selector.register(p.stdout,selectors.EVENT_READ,'stdout')
            selector.register(p.stderr,selectors.EVENT_READ,'stderr')
            if remaining is not None:
                selector.register(p.stdin,selectors.EVENT_WRITE,'stdin')
            stdout_open=True
            while True:
                left=deadline-time.monotonic()
                if left<=0:
                    raise subprocess.TimeoutExpired(self.command,timeout)
                events=selector.select(left)
                for key,_ in events:
                    fd=key.fileobj.fileno()
                    if key.data=='stdin':
                        try:
                            n=os.write(fd,remaining[:65536])
                        except BlockingIOError:
                            continue
                        except BrokenPipeError:
                            selector.unregister(key.fileobj)
                            remaining=None
                            continue
                        remaining=remaining[n:]
                        if not remaining:
                            selector.unregister(key.fileobj)
                    elif key.data=='stderr':
                        try: chunk=os.read(fd,65536)
                        except BlockingIOError: continue
                        if chunk:self.note_stderr(chunk)
                        else:selector.unregister(key.fileobj)
                    else:
                        try:chunk=os.read(fd,65536)
                        except BlockingIOError:continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                            stdout_open=False
                            continue
                        output.extend(chunk)
                        if expected is None and len(output)>=4:
                            size=struct.unpack_from('!I',output)[0]
                            if size<1 or size>MAX_FRAME:
                                raise ValueError('climb_assembly_frame_bound')
                            expected=4+size
                        if expected is not None and len(output)>expected:
                            raise ValueError('climb_assembly_frame_mismatch')
                if expected is not None and len(output)==expected:
                    if remaining is not None and len(remaining):
                        raise ValueError('climb_assembly_frame_out_of_order')
                    return bytes(output)
                if not stdout_open and not any(key.data=='stderr' for key in selector.get_map().values()):
                    raise SessionFailed(self.stderr(),p.wait(timeout=max(.01,deadline-time.monotonic())))

    def call(self,data,timeout):
        self.requests+=1
        self.bytes+=len(data)
        result=self.exchange(struct.pack('!I',len(data))+data,None,timeout)
        return result[4:]


class Scope:
    def __init__(self):
        self.child=None
        self.disabled=False
        self.owner=threading.get_ident()

    def close(self):
        if self.child is not None:
            child,self.child=self.child,None
            child.close()

    def call(self,command,data,timeout):
        started=time.monotonic()
        if self.disabled:return None
        if self.child is not None and not self.child.reusable(command,len(data)):
            self.close()
        if self.child is None:
            try:
                self.child=Child(command)
            except BootRefused:
                self.disabled=True
                return None
        try:
            remaining=timeout-(time.monotonic()-started)
            if remaining<=0:
                raise subprocess.TimeoutExpired(command,timeout)
            return self.child.call(data,remaining)
        except (OSError,ValueError,SessionFailed,subprocess.TimeoutExpired):
            self.close()
            raise


@contextmanager
def session():
    # Reentrant calls use the bounded existing scope; ContextVar avoids sharing
    # a child across independent foreground threads or unrelated work.
    if _current.get() is not None:
        yield
        return
    scope=Scope()
    marker=_current.set(scope)
    try:
        yield
    finally:
        try:scope.close()
        finally:_current.reset(marker)


def run(operation,command,data,timeout):
    scope=_current.get()
    if scope is None or scope.owner!=threading.get_ident():return None
    if operation not in PURE:
        scope.close()
        return None
    return scope.call(command,data,timeout)


def invalidate():
    scope=_current.get()
    if scope is not None and scope.owner==threading.get_ident():
        scope.close()

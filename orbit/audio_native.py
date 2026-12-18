"""Capture du microphone sur macOS, sans ffmpeg : CoreAudio AudioQueue via ctypes.

Ce module est prévu pour tourner dans un **processus séparé** (``python -m
orbit.audio_native``) : il écrit du PCM 16 bits mono sur sa sortie standard. Si
CoreAudio refuse ou si l'autorisation micro manque, il sort proprement avec un
code d'erreur — Orbit affiche alors la raison au lieu de planter.

Pourquoi un processus séparé : CoreAudio passe par des rappels C. Une erreur de
type dans ces rappels ferait tomber tout le processus ; isolée ici, elle ne tue
que la capture, que le nœud peut relancer ou désactiver.
"""

from __future__ import annotations

import ctypes
import os
import signal
import sys
import time

RATE = 16000
CHANNELS = 1
BITS = 16
BUFFER_SECONDS = 0.2
BUFFERS = 3

_LPCM = 0x6C70636D  # 'lpcm'
_FLAGS = 4 | 8      # signed integer + packed


class AudioStreamBasicDescription(ctypes.Structure):
    _fields_ = [
        ("mSampleRate", ctypes.c_double),
        ("mFormatID", ctypes.c_uint32),
        ("mFormatFlags", ctypes.c_uint32),
        ("mBytesPerPacket", ctypes.c_uint32),
        ("mFramesPerPacket", ctypes.c_uint32),
        ("mBytesPerFrame", ctypes.c_uint32),
        ("mChannelsPerFrame", ctypes.c_uint32),
        ("mBitsPerChannel", ctypes.c_uint32),
        ("mReserved", ctypes.c_uint32),
    ]


class AudioQueueBuffer(ctypes.Structure):
    _fields_ = [
        ("mAudioDataBytesCapacity", ctypes.c_uint32),
        ("mAudioData", ctypes.c_void_p),
        ("mAudioDataByteSize", ctypes.c_uint32),
        ("mUserData", ctypes.c_void_p),
        ("mPacketDescriptionCapacity", ctypes.c_uint32),
        ("mPacketDescriptions", ctypes.c_void_p),
        ("mPacketDescriptionCount", ctypes.c_uint32),
    ]


def _framework(name: str) -> ctypes.CDLL | None:
    try:
        return ctypes.CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")
    except OSError:
        return None


def available() -> tuple[bool, str]:
    if sys.platform != "darwin":
        return False, "réservé à macOS"
    if _framework("AudioToolbox") is None:
        return False, "AudioToolbox introuvable"
    return True, "CoreAudio AudioQueue (microphone)"


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if sys.platform != "darwin":
        print("audio_native : macOS uniquement", file=sys.stderr)
        return 2
    seconds = 0.0
    if "--seconds" in argv:
        try:
            seconds = float(argv[argv.index("--seconds") + 1])
        except (IndexError, ValueError):
            seconds = 0.0
    rate = RATE
    if "--rate" in argv:
        try:
            rate = int(argv[argv.index("--rate") + 1])
        except (IndexError, ValueError):
            rate = RATE

    toolbox = _framework("AudioToolbox")
    if toolbox is None:
        print("AudioToolbox indisponible", file=sys.stderr)
        return 3

    frames = int(rate * BUFFER_SECONDS)
    size = frames * CHANNELS * (BITS // 8)
    writing = {"stopped": False}

    queue = ctypes.c_void_p()
    callback_type = ctypes.CFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(AudioQueueBuffer),
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
    )

    def on_buffer(_user, _queue, buffer_ptr, _time, _packets, _descs) -> None:
        buffer = buffer_ptr.contents
        if buffer.mAudioData and buffer.mAudioDataByteSize:
            try:
                os.write(1, ctypes.string_at(buffer.mAudioData, buffer.mAudioDataByteSize))
            except OSError:
                writing["stopped"] = True
        if not writing["stopped"]:
            toolbox.AudioQueueEnqueueBuffer(ctypes.c_void_p(_queue), buffer_ptr, 0, None)

    callback = callback_type(on_buffer)

    desc = AudioStreamBasicDescription(
        mSampleRate=float(rate),
        mFormatID=_LPCM,
        mFormatFlags=_FLAGS,
        mBytesPerPacket=CHANNELS * (BITS // 8),
        mFramesPerPacket=1,
        mBytesPerFrame=CHANNELS * (BITS // 8),
        mChannelsPerFrame=CHANNELS,
        mBitsPerChannel=BITS,
        mReserved=0,
    )

    status = toolbox.AudioQueueNewInput(
        ctypes.byref(desc), callback, None, None, None, 0, ctypes.byref(queue)
    )
    if status != 0 or not queue:
        print(f"AudioQueueNewInput a échoué ({status}) — autorisation micro refusée ?", file=sys.stderr)
        return 4

    buffers = []
    for _ in range(BUFFERS):
        buffer = ctypes.c_void_p()
        status = toolbox.AudioQueueAllocateBuffer(queue, size, ctypes.byref(buffer))
        if status != 0 or not buffer:
            print(f"AudioQueueAllocateBuffer a échoué ({status})", file=sys.stderr)
            toolbox.AudioQueueDispose(queue, True)
            return 5
        buffers.append(buffer)
        toolbox.AudioQueueEnqueueBuffer(queue, buffer, 0, None)

    status = toolbox.AudioQueueStart(queue, None)
    if status != 0:
        print(f"AudioQueueStart a échoué ({status}) — microphone indisponible ?", file=sys.stderr)
        toolbox.AudioQueueDispose(queue, True)
        return 6

    def stop(_signum=None, _frame=None):
        writing["stopped"] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    deadline = time.time() + seconds if seconds > 0 else None
    try:
        while not writing["stopped"]:
            time.sleep(0.1)
            if deadline is not None and time.time() > deadline:
                break
    finally:
        toolbox.AudioQueueStop(queue, True)
        toolbox.AudioQueueDispose(queue, True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

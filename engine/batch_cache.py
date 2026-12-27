"""Bounded, user-protected binary index for large single-statement OceanBase dumps."""
import json
import os
import secrets
from struct import Struct

from dump import BatchIndex, require

# The fixed-width entries are mostly SHA-256 bytes. Compressing a base64
# representation allocates several copies of the entire statement index.
THRESHOLD = 4 * 1024**2
_BLOCK = 4 * 1024**2
_LENGTH = Struct('>I')
_FRAME = Struct('>4sI')
_MAX = 64 * 1024**2


def _write(stream, seq, raw):
    from privacy import crypt
    require(0 < len(raw) < _MAX, 'Index block too large')
    sealed = crypt(_FRAME.pack(b'DBI2', seq) + raw)
    require(0 < len(sealed) < _MAX, 'Protected index block too large')
    stream.write(_LENGTH.pack(len(sealed)))
    stream.write(sealed)


def _read(stream, seq):
    from privacy import crypt
    head = stream.read(_LENGTH.size)
    require(len(head) == _LENGTH.size, 'Truncated index length')
    length, = _LENGTH.unpack(head)
    require(0 < length < _MAX, 'Corrupt index length')
    sealed = stream.read(length)
    require(len(sealed) == length, 'Truncated index block')
    raw = crypt(sealed, decrypt=True)
    require(len(raw) > _FRAME.size and _FRAME.unpack_from(raw) == (b'DBI2', seq),
            'Unexpected index record or sequence')
    return memoryview(raw)[_FRAME.size:]


def save(path, payload, tables):
    """Bind each ordered byte range to the protected manifest. Never spill plaintext."""
    from privacy import MAGIC
    tmp = path.with_suffix('.' + secrets.token_hex(10) + '.tmp')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stream = tmp.open('xb')
    try:
        with stream:
            stream.write(MAGIC + b'B')
            _write(stream, 0, json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode())
            buf = bytearray()
            seq = 1
            for table in tables:
                for raw in table.batches.buffers():
                    while raw:
                        take = min(len(raw), _BLOCK - len(buf))
                        buf.extend(raw[:take])
                        raw = raw[take:]
                        if len(buf) == _BLOCK:
                            _write(stream, seq, buf)
                            seq += 1
                            buf.clear()
            if buf:
                _write(stream, seq, buf)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load(stream):
    payload = json.loads(bytes(_read(stream, 0)))
    require(payload.get('format') == 2 and payload.get('kind') == 'dump',
            'Unexpected binary index')
    chunk = memoryview(b'')
    seq = 1
    for entry in payload['tables']:
        size, expected = entry[-1]
        require(size >= 0 and size % BatchIndex.record.size == 0, 'Corrupt batch index')
        # Only grow the index with bytes from validated records. A claimed
        # size from the manifest never drives a large allocation directly.
        index = BatchIndex()
        while index.byte_size < size:
            if not chunk:
                chunk = _read(stream, seq)
                seq += 1
                require(0 < len(chunk) <= _BLOCK, 'Corrupt index block')
            take = min(len(chunk), size - index.byte_size)
            index.extend_cached(chunk[:take])
            chunk = chunk[take:]
        require(index.digest() == expected, 'Batch index digest mismatch')
        entry[-1] = index
    require(not chunk and not stream.read(1), 'Trailing index data')
    return payload
